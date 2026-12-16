# Copyright 2021 - 2026 Universität Tübingen, DKFZ, EMBL, and Universität zu Köln
# for the German Human Genome-Phenome Archive (GHGA)
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#

"""
Apache Kafka-specific subscriber provider corresponding to the
`EventSubscriberProtocol`.

Require dependencies of the `akafka` extra. See the `pyproject.toml`.
"""

import asyncio
import base64
import json
import logging
import ssl
from collections import defaultdict
from collections.abc import Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any, Literal, Protocol, TypeVar, cast
from uuid import UUID, uuid4

from aiokafka import AIOKafkaConsumer
from aiokafka.errors import MessageSizeTooLargeError
from opentelemetry import trace
from opentelemetry.propagate import extract
from opentelemetry.propagators import textmap
from pydantic import UUID4, ValidationError

from hexkit.base import InboundProviderBase
from hexkit.correlation import (
    InvalidCorrelationIdError,
    correlation_id_from_str,
    new_correlation_id,
    set_correlation_id,
)
from hexkit.custom_types import Ascii, JsonObject
from hexkit.protocols.daosub import DaoSubscriberProtocol, DtoValidationError
from hexkit.protocols.eventpub import EventPublisherProtocol
from hexkit.protocols.eventsub import DLQSubscriberProtocol, EventSubscriberProtocol
from hexkit.providers.akafka.config import KafkaConfig
from hexkit.providers.akafka.provider.utils import (
    generate_client_id,
    generate_ssl_context,
)
from hexkit.utils import now_utc_ms_prec

log = logging.getLogger(__name__)

CHANGE_EVENT_TYPE = "upserted"
DELETE_EVENT_TYPE = "deleted"
EventOrDaoSubProtocol = DaoSubscriberProtocol | EventSubscriberProtocol
TextmapHeaders = Sequence[tuple[str, bytes | None]]

tracer = trace.get_tracer_provider().get_tracer("hexkit.providers.akafka")


class AIOKafkaOtelContextExtractor(textmap.Getter[TextmapHeaders]):
    """OpenTelemetry context extractor.

    This is slighlty adapted from the aiokafka instrumentation library.
    """

    def get(self, carrier: TextmapHeaders, key: str) -> list[str] | None:
        """Extract specific OpenTelemetry header from propagated context"""
        if carrier is None:
            return None

        for item_key, value in carrier:
            if item_key == key and value is not None:
                return [value.decode(errors="replace")]
        return None

    def keys(self, carrier: TextmapHeaders) -> list[str]:
        """Get all headers from propagated context"""
        if carrier is None:
            return []
        return [key for (key, value) in carrier]


class ComboTranslator(EventSubscriberProtocol):
    """Takes a list of translators implementing either the `DaoSubscriberProtocol`,
    `EventSubscriberProtocol`, or both, and create a single translator
    implementing the `EventSubscriberProtocol`. This basically bundles the
    passed-in translators, with the resulting combo translator acting as a router
    that directs the event information to the appropriate translator based on
    its `topic` and `type`.
    """

    topics_of_interest: list[str]
    types_of_interest: list[str]

    def __init__(
        self,
        *,
        translators: Sequence[EventOrDaoSubProtocol],
    ):
        self.translators: dict[str, dict[str, EventOrDaoSubProtocol]] = defaultdict(
            dict
        )
        self.topics_of_interest = []
        self.types_of_interest = []
        uses_outbox = False

        outbox_topics: list[str] = []
        non_outbox_topics: list[str] = []
        for translator in translators:
            if isinstance(translator, DaoSubscriberProtocol):
                outbox_topics.append(translator.event_topic)
                self.translators[translator.event_topic][CHANGE_EVENT_TYPE] = translator
                self.translators[translator.event_topic][DELETE_EVENT_TYPE] = translator
                uses_outbox = True
            elif isinstance(translator, EventSubscriberProtocol):
                # This looks like a looping no-no, but in reality is only a handful of
                #  iterations and it ensures we route the event to the right translator
                self.types_of_interest.extend(translator.types_of_interest)
                non_outbox_topics.extend(dict.fromkeys(translator.topics_of_interest))
                for topic in translator.topics_of_interest:
                    for type_ in translator.types_of_interest:
                        if type_ in self.translators[topic]:
                            raise ValueError(
                                "Got multiple EventSubscriberProtocol-compliant"
                                + " translators trying to consume from the same topic"
                                + " and type."
                            )
                        self.translators[topic][type_] = translator
        if uses_outbox:
            self.types_of_interest.append(CHANGE_EVENT_TYPE)
            self.types_of_interest.append(DELETE_EVENT_TYPE)

        if len(set(outbox_topics)) != len(outbox_topics):
            raise ValueError(
                "Got multiple DaoSubscriberProtocol-compliant translators trying to"
                + " consume from the same event topic."
            )
        self.topics_of_interest.extend(outbox_topics)
        self.topics_of_interest.extend(non_outbox_topics)

    async def _consume_validated(
        self,
        *,
        payload: JsonObject,
        type_: Ascii,
        topic: Ascii,
        key: Ascii,
        event_id: UUID4,
    ) -> None:
        """
        Receive and process an event with already validated topic, type, and key.

        Args:
            payload: The data/payload to send with the event.
            type_: The type of the event.
            topic: Name of the topic the event was published to.
            key: A key used for routing the event.
            event_id: The unique identifier of the event.
        """
        # The subscriber filters by topic and by type separately, so a type of
        # interest can still arrive on a topic that has no translator for it.
        # Such an event is ignored, like one whose type is of no interest at all.
        translator = self.translators.get(topic, {}).get(type_)
        if translator is None:
            log.info(
                "Ignored event of type '%s' on topic '%s': no translator handles"
                + " this type on this topic. Key=%s, event_id=%s.",
                type_,
                topic,
                key,
                event_id,
            )
            return

        if isinstance(translator, DaoSubscriberProtocol):
            if type_ == CHANGE_EVENT_TYPE:
                try:
                    dto = translator.dto_model.model_validate(payload)
                except ValidationError as error:
                    # Only the failed fields: the values may be personal data, and
                    # the subscriber logs this error when it sends the event to the DLQ
                    problems = "; ".join(
                        f"{'.'.join(str(part) for part in problem['loc']) or 'payload'}:"
                        + f" {problem['msg']} [type={problem['type']}]"
                        for problem in error.errors(
                            include_input=False, include_url=False
                        )
                    )
                    message = (
                        f"The event of type {type_} on topic {topic}"
                        + f" was not valid wrt. the DTO model: {problems}."
                    )
                    raise DtoValidationError(message) from None

                await translator.changed(resource_id=key, update=dto)

            else:
                # a deletion event:
                await translator.deleted(resource_id=key)
        else:
            await translator.consume(
                payload=payload, type_=type_, topic=topic, key=key, event_id=event_id
            )


class HeaderNames:
    """Encapsulated constants for event header values"""

    EVENT_ID = "event_id"
    CORRELATION_ID = "correlation_id"
    ORIGINAL_TOPIC = "original_topic"
    ORIGINAL_EVENT_ID = "original_event_id"
    EXC_CLASS = "exc_class"
    EXC_MSG = "exc_msg"
    SERVICE_NAME = "service"


class ConsumerEvent(Protocol):
    """Duck type of an event as received from a KafkaConsumerCompatible.

    The key and value are what the deserializers return, a marker for a part that
    could not be decoded among them.
    """

    topic: str
    key: "str | _UndecodableRecordPart"
    value: "JsonObject | _UndecodableRecordPart"
    headers: Sequence[tuple[str, bytes | None]]
    partition: int
    offset: int
    timestamp: int


def utc_datetime_from_ms(ms: int) -> datetime:
    """Convert an integer representing UNIX time in milliseconds to a utc timestamp"""
    # python's datetime.fromtimestamp expects seconds, so we divide by 1000
    return datetime.fromtimestamp(ms / 1000, tz=UTC)


@dataclass
class ExtractedEventInfo:
    """A class encapsulating the data extracted from a `ConsumerEvent`-like object.

    This data includes the topic, type, payload, key, headers, and timestamp of the
    event. If the timestamp is specified in `kwargs`, it will be set to the
    event's timestamp. If the event is not available, it will use the current time.
    """

    topic: Ascii
    type_: Ascii
    payload: JsonObject
    key: Ascii
    event_id: UUID4
    headers: dict[str, str]  # These are the *remaining* headers

    def __init__(self, event: ConsumerEvent | None = None, **kwargs):
        """Initialize an instance of ExtractedEventInfo."""
        self.topic = kwargs.get("topic", event.topic if event else "")
        self.payload = kwargs.get("payload", event.value if event else "")
        self.key = kwargs.get("key", event.key if event else "")
        self.headers = kwargs.get("headers", headers_as_dict(event) if event else {})
        self.headers = cast(dict, self.headers)
        self.type_ = kwargs.get("type_", self.headers.pop("type", ""))

        # Retrieve the event ID from the headers or kwargs.
        event_id = kwargs.get("event_id", self.headers.pop(HeaderNames.EVENT_ID, ""))
        if isinstance(event_id, UUID):
            # If it is a UUID, use it directly
            self.event_id = event_id
        else:
            try:
                self.event_id = UUID(event_id)
            except ValueError:
                # Generate a new UUID, but log a warning including the encountered value
                new_event_id = uuid4()
                found_val = (
                    f"Invalid event_id encountered: {event_id}"
                    if event_id
                    else "No event_id header found"
                )

                log.warning(
                    "%s. Generated a new one: %s.",
                    found_val,
                    new_event_id,
                )
                self.event_id = new_event_id

    @property
    def encoded_headers(self) -> list[tuple[str, bytes]]:
        """Return the headers as a list of 2-tuples with the values encoded as bytes."""
        return [(name, value.encode("ascii")) for name, value in self.headers.items()]

    def asdict(self) -> dict[str, Any]:
        """Return result of `dataclasses.asdict()` on the instance"""
        return asdict(self)


@dataclass
class DLQEventInfo(ExtractedEventInfo):
    """ExtractedEventInfo plus timestamp information"""

    timestamp: datetime

    def __init__(self, event: ConsumerEvent | None = None, **kwargs):
        """Initialize an instance of ExtractedEventInfo."""
        timestamp = now_utc_ms_prec()
        if event is not None:
            try:
                timestamp = utc_datetime_from_ms(event.timestamp)
            except (OverflowError, OSError, ValueError) as err:
                log.warning(
                    "Event timestamp %r is out of range (%s), using the current time.",
                    event.timestamp,
                    err,
                )
        self.timestamp = kwargs.pop("timestamp", timestamp)
        super().__init__(event=event, **kwargs)


def headers_as_dict(event: ConsumerEvent) -> dict[str, str]:
    """Extract the headers from a ConsumerEvent object and return them as a dict.

    Values are decoded as UTF-8, with undecodable bytes replaced, and a null value
    becomes an empty string, so a foreign header never stops the consumer.
    """
    return {
        name: value.decode("utf-8", errors="replace") if value is not None else ""
        for name, value in event.headers
    }


@dataclass(frozen=True)
class _UndecodableRecordPart:
    """What a deserializer returns for a key or value it cannot decode.

    aiokafka runs the deserializers before it advances the position, so one that
    raises yields the same record forever; returning this marker instead lets the
    subscriber handle the record and move on.
    """

    raw: bytes | None
    error: str
    is_json: bool = False
    json_value: Any = None


_JSON_TYPE_NAMES = {
    list: "an array",
    str: "a string",
    int: "a number",
    float: "a number",
    bool: "a boolean",
    type(None): "null",
}

# The most characters of an exception class name or escaped key in a DLQ copy
_DLQ_HEADER_MAX_CHARS = 1000
# The most characters of an exception text in a DLQ copy; a validation error with
# several entries runs long, and whoever resolves the event needs all of it
_DLQ_EXC_MSG_MAX_CHARS = 4000
# The exception text kept when a DLQ copy is too large with the full one
_DLQ_SHORT_EXC_MSG_CHARS = 200
# Room for the headers and the JSON around the payload of a malformed record's DLQ copy
_DLQ_ENVELOPE_BYTES = 8192


def _deserialize_key(raw: bytes | None) -> str | _UndecodableRecordPart:
    """Decode a record key as ASCII; a null key becomes an empty string."""
    if raw is None:
        return ""
    try:
        return raw.decode("ascii")
    except Exception:
        return _UndecodableRecordPart(raw=raw, error="key is not ASCII")


def _deserialize_value(raw: bytes | None) -> JsonObject | _UndecodableRecordPart:
    """Decode a record value as a JSON object."""
    if raw is None:
        return _UndecodableRecordPart(raw=None, error="value is null (a tombstone)")
    try:
        value = json.loads(raw)
    except Exception as err:  # also RecursionError for deeply nested input
        return _UndecodableRecordPart(raw=raw, error=f"value is not valid JSON: {err}")
    if not isinstance(value, dict):
        kind = _JSON_TYPE_NAMES.get(type(value), "not an object")
        return _UndecodableRecordPart(
            raw=raw,
            error=f"value is {kind}, not a JSON object",
            is_json=True,
            json_value=value,
        )
    return value


def _ascii_for_header(text: str, *, max_chars: int = _DLQ_HEADER_MAX_CHARS) -> str:
    """Make text safe for a DLQ header, which the publisher encodes as ASCII."""
    escaped = text.encode("ascii", errors="backslashreplace").decode("ascii")
    return escaped[:max_chars]


def _wrap_undecodable_value(
    part: _UndecodableRecordPart, *, max_bytes: int
) -> JsonObject:
    """Build a JSON object that carries an undecodable value to the DLQ.

    The raw bytes are cut so that their base64 text stays within `max_bytes`.
    """
    if part.is_json:
        wrapped: JsonObject = {"non_object_value": part.json_value}
        if len(json.dumps(wrapped)) <= max_bytes:
            return wrapped
    wrapper: dict[str, Any] = {"raw_value_b64": None, "decode_error": part.error}
    if part.raw is not None:
        raw = part.raw
        limit = max(max_bytes, 0) // 4 * 3
        if len(raw) > limit:
            raw = raw[:limit]
            wrapper["raw_value_truncated"] = True
        wrapper["raw_value_b64"] = base64.b64encode(raw).decode("ascii")
    return wrapper


KCC = TypeVar("KCC")


class KafkaConsumerCompatible(Protocol):
    """A python duck type protocol describing an AIOKafkaConsumer or equivalent."""

    def __init__(  # noqa: PLR0913
        self,
        *topics: Ascii,
        bootstrap_servers: str,
        security_protocol: str,
        ssl_context: ssl.SSLContext | None,
        client_id: str,
        group_id: str,
        auto_offset_reset: Literal["earliest"],
        enable_auto_commit: bool,
        key_deserializer: Callable[[bytes | None], Any],
        value_deserializer: Callable[[bytes | None], Any],
        max_partition_fetch_bytes: int,
    ):
        """
        Initialize the consumer with some config params.

        Args:
            bootstrap_servers:
                Comma-separated list of connection strings pointing to the kafka
                brokers.
            client_id:
                A globally unique ID identifying the Kafka client.
            group_id:
                An identifier for the consumer group.
            auto_offset_reset:
                Can be set to "earliest".
            enable_auto_commit:
                Whether to enable auto-committing of offsets.
            key_deserializer:
                Function to deserialize the keys into strings. Must not raise.
            value_deserializer:
                Function to deserialize the values into JSON objects. Must not raise.
            max_partition_fetch_bytes:
                Maximum receivable message size
        """
        ...

    async def commit(self, offsets=None):
        """Commit offsets to Kafka Broker."""
        ...

    async def start(self) -> None:
        """Setup the consumer."""
        ...

    async def stop(self) -> None:
        """Teardown the consumer."""
        ...

    def __aiter__(self: KCC) -> KCC:
        """Returns an async iterator for iterating through events."""
        ...

    async def __anext__(self) -> ConsumerEvent:
        """Used to get the next event."""
        ...


class KafkaEventSubscriber(InboundProviderBase):
    """Apache Kafka-specific event subscription provider."""

    class MalformedRecordError(RuntimeError):
        """Raised when a record's key or value cannot be decoded and the DLQ is off."""

        def __init__(self, *, problems: Sequence[str]):
            super().__init__("Malformed record: " + "; ".join(problems) + ".")

    class RetriesExhaustedError(RuntimeError):
        """Raised when an event has been retried the maximum number of times."""

        def __init__(self, *, event_type: str, max_retries: int):
            msg = f"All retries (total of {max_retries}) exhausted for '{event_type}' event."
            super().__init__(msg)

    class RetriesLeftError(ValueError):
        """Raised when the value for `retries_left` is invalid."""

        def __init__(self, *, retries_left: int, max_retries: int):
            msg = (
                f"Invalid value for retries_left: {retries_left} (should be between"
                + f" 1 and {max_retries}, inclusive)."
            )
            super().__init__(msg)

    @classmethod
    @asynccontextmanager
    async def construct(
        cls,
        *,
        config: KafkaConfig,
        translator: EventSubscriberProtocol | DLQSubscriberProtocol,
        kafka_consumer_cls: type[KafkaConsumerCompatible] = AIOKafkaConsumer,
        dlq_publisher: EventPublisherProtocol | None = None,
    ):
        """
        Setup and teardown KafkaEventSubscriber instance with some config params.

        Args:
            config:
                Config parameters needed for connecting to Apache Kafka.
            translator (EventSubscriberProtocol):
                The translator that translates between the protocol (mentioned in the
                type annotation) and an application-specific port
                (according to the triple hexagonal architecture).
            dlq_publisher:
                A running instance of a publishing provider that implements the
                EventPublisherProtocol, such as KafkaEventPublisher. Can be None if
                not using the dead letter queue. It is used to publish events to the DLQ.
            kafka_consumer_cls:
                Overwrite the used Kafka consumer class. Only intended for unit testing.
        """
        client_id = generate_client_id(
            service_name=config.service_name, instance_id=config.service_instance_id
        )
        using_dlq_protocol = isinstance(translator, DLQSubscriberProtocol)

        topics = (
            [config.kafka_dlq_topic]
            if using_dlq_protocol
            else translator.topics_of_interest  # type: ignore[union-attr]
        )

        if config.kafka_enable_dlq:
            if using_dlq_protocol:
                config = config.model_copy(update={"kafka_enable_dlq": False})
                log.warning(
                    "Can't enable DLQ when using DLQSubscriberProtocol. Disabling DLQ."
                )
            else:
                topics.append("retry-" + config.service_name)
                if dlq_publisher is None:
                    error = ValueError(
                        "A publisher is required when the DLQ is enabled."
                    )
                    log.error(error)
                    raise error

        consumer = kafka_consumer_cls(
            *topics,
            bootstrap_servers=",".join(config.kafka_servers),
            security_protocol=config.kafka_security_protocol,
            ssl_context=generate_ssl_context(config),
            client_id=client_id,
            group_id=config.service_name,
            auto_offset_reset="earliest",
            enable_auto_commit=False,
            key_deserializer=_deserialize_key,
            value_deserializer=_deserialize_value,
            max_partition_fetch_bytes=config.kafka_max_message_size,
        )

        await consumer.start()
        try:
            yield cls(
                consumer=consumer,
                translator=translator,
                dlq_publisher=dlq_publisher,
                config=config,
            )
        finally:
            await consumer.stop()

    def __init__(
        self,
        *,
        consumer: KafkaConsumerCompatible,
        translator: EventSubscriberProtocol | DLQSubscriberProtocol,
        config: KafkaConfig,
        dlq_publisher: EventPublisherProtocol | None = None,
    ):
        """Please do not call directly! Should be called by the `construct` method.
        Args:
            consumer:
                hands over a started AIOKafkaConsumer.
            translator (EventSubscriberProtocol):
                The translator that translates between the protocol (mentioned in the
                type annotation) and an application-specific port
                (according to the triple hexagonal architecture).
            dlq_publisher:
                A running instance of a publishing provider that implements the
                EventPublisherProtocol, such as KafkaEventPublisher. Can be None if
                not using the dead letter queue. It is used to publish events to the DLQ.
            config:
                The KafkaConfig instance
        """
        self._using_dlq_protocol = isinstance(translator, DLQSubscriberProtocol)
        self._consumer = consumer
        self._translator = translator
        self._types_whitelist = (
            [] if self._using_dlq_protocol else translator.types_of_interest  # type: ignore
        )
        self._dlq_publisher = dlq_publisher
        self._retry_topic = "retry-" + config.service_name
        self._dlq_topic = config.kafka_dlq_topic
        self._service_name = config.service_name
        self._max_retries = config.kafka_max_retries
        self._enable_dlq = config.kafka_enable_dlq
        self._retry_backoff = config.kafka_retry_backoff
        self._max_message_size = config.kafka_max_message_size

    async def _publish_to_dlq(self, *, event: ExtractedEventInfo, exc: Exception):
        """Publish the event to the corresponding DLQ topic.

        The exception instance is included in the headers, but is split into the class
        name and the string representation of the exception.

        **Note**: A new event ID is generated for the DLQ event, as it is a new event
        that is being published to the DLQ topic. The original event ID is included
        in the headers to aid in debugging and tracing the original event that caused
        the DLQ event to be published.

        Args
        - `event`: The event to publish to the DLQ.
        - `exc`: The exception that caused the event to be published to the DLQ.
        """
        dlq_event_id = uuid4()
        log.debug(
            "About to publish event to DLQ topic '%s'. DLQ event_id=%s, original_event_id=%s.",
            self._dlq_topic,
            dlq_event_id,
            event.event_id,
        )
        headers = {
            HeaderNames.EXC_CLASS: _ascii_for_header(exc.__class__.__name__),
            HeaderNames.EXC_MSG: _ascii_for_header(
                str(exc), max_chars=_DLQ_EXC_MSG_MAX_CHARS
            ),
            HeaderNames.ORIGINAL_TOPIC: event.topic,
            HeaderNames.ORIGINAL_EVENT_ID: str(event.event_id),
            HeaderNames.SERVICE_NAME: self._service_name,
        }

        await self._publish_dlq_copy(
            event=event, dlq_event_id=dlq_event_id, headers=headers
        )
        log.info(
            "Published event to DLQ topic '%s'. DLQ event_id=%s, original_event_id=%s.",
            self._dlq_topic,
            dlq_event_id,
            event.event_id,
        )

    async def _publish_dlq_copy(
        self, *, event: ExtractedEventInfo, dlq_event_id: UUID, headers: dict[str, str]
    ) -> None:
        """Publish the DLQ copy of an event, shrinking it if it is too large.

        The copy is encoded as ASCII JSON and carries extra headers, so it can outgrow
        a record that fit; raising would stop the consumer on it. A short exception
        message comes first, then the payload as base64-encoded JSON, cut to fit.
        """

        async def publish(payload: JsonObject) -> None:
            await self._dlq_publisher.publish(  # type: ignore
                payload=payload,
                type_=event.type_,
                topic=self._dlq_topic,
                key=event.key,
                event_id=dlq_event_id,
                headers=headers,
            )

        try:
            await publish(event.payload)
            return
        except MessageSizeTooLargeError as err:
            log.warning(
                "The DLQ copy of event %s is too large (%s), retrying with a short"
                + " exception message.",
                event.event_id,
                err,
            )
        headers[HeaderNames.EXC_MSG] = headers[HeaderNames.EXC_MSG][
            :_DLQ_SHORT_EXC_MSG_CHARS
        ]
        try:
            await publish(event.payload)
            return
        except MessageSizeTooLargeError as err:
            log.error(
                "The DLQ copy of event %s is still too large (%s), publishing its"
                + " payload as base64-encoded JSON, cut if it does not fit.",
                event.event_id,
                err,
            )
        try:
            # UTF-8 is more compact than the escaped ASCII the publisher writes
            raw = json.dumps(
                event.payload, ensure_ascii=False, separators=(",", ":")
            ).encode("utf-8")
        except UnicodeEncodeError:  # a lone surrogate
            raw = json.dumps(event.payload, separators=(",", ":")).encode("ascii")
        await publish(
            _wrap_undecodable_value(
                _UndecodableRecordPart(
                    raw=raw, error="payload too large for the DLQ, kept as JSON"
                ),
                max_bytes=self._max_message_size - _DLQ_ENVELOPE_BYTES - len(event.key),
            )
        )

    async def _retry_event(self, *, event: ExtractedEventInfo, retries_left: int):
        """Retry the event until the maximum number of retries is reached.

        If the retry fails, this method is called again with `retries_left` decremented.

        Raises:
        - `RetriesExhaustedError`: If all retries are exhausted without success.
        - `RetriesLeftError`: If the value for `retries_left` is invalid.
        """
        # Check if retries_left is valid.
        if not 0 < retries_left <= self._max_retries:
            error = self.RetriesLeftError(
                retries_left=retries_left, max_retries=self._max_retries
            )
            log.error(error)
            raise error

        # Decrement retries_left and calculate backoff time, then wait and retry.
        retries_left -= 1
        retry_number = self._max_retries - retries_left
        backoff_time = self._retry_backoff * 2 ** (retry_number - 1)
        try:
            log.info(
                "Retry %i of %i for event beginning in %i seconds. Topic=%s,"
                + " type=%s, key=%s, event_id=%s.",
                retry_number,
                self._max_retries,
                backoff_time,
                event.topic,
                event.type_,
                event.key,
                event.event_id,
            )
            await asyncio.sleep(backoff_time)
            await self._translator_consume(event=event)
        except Exception as err:
            if retries_left > 0:
                await self._retry_event(event=event, retries_left=retries_left)
            else:
                raise self.RetriesExhaustedError(
                    event_type=event.type_, max_retries=self._max_retries
                ) from err

    async def _translator_consume(self, *, event: ExtractedEventInfo):
        """Pass event to consumer with args adjusted for protocol type."""
        args = asdict(event)
        if not self._using_dlq_protocol:
            # the reason we don't pop 'timestamp' here is because timestamp is only
            # provided if using the DLQ protocol. However, both protocols pass headers
            args.pop("headers")
        await self._translator.consume(**args)

    def _log_failure_for_dlq(self, *, event: ExtractedEventInfo, exc: Exception):
        """Log the error that sends an event to the DLQ, with its traceback.

        This is the one log of a failed event that carries the traceback, so the
        code that raised the error does not need to log it as well.
        """
        log.error(
            "Failed to consume event, sending it to the DLQ topic (%s)."
            + " Topic=%s, type=%s, key=%s, event_id=%s.",
            self._dlq_topic,
            event.topic,
            event.type_,
            event.key,
            event.event_id,
            exc_info=exc,
        )

    async def _handle_consumption(self, *, event: ExtractedEventInfo):
        """Try to pass the event to the translator.

        If the event fails:
        1. Retry until retries are exhausted, if retries are configured.
        2. Publish event to DLQ topic if the DLQ is enabled. Done afterward.
           or
        3. Allow failure with unhandled error if the DLQ is not enabled. This is the
           pre-DLQ behavior.

        In the case that the event is published to the DLQ topic, the event ID will be
        added as a header to aid in debugging.
        """
        try:
            await self._translator_consume(event=event)
        except Exception as underlying_error:
            log.warning(
                "Failed initial attempt to consume event. Topic=%s, type=%s,"
                + " key=%s, event_id=%s.",
                event.topic,
                event.type_,
                event.key,
                event.event_id,
            )

            if not self._max_retries:
                if not self._enable_dlq:
                    raise  # re-raise Exception
                self._log_failure_for_dlq(event=event, exc=underlying_error)
                await self._publish_to_dlq(event=event, exc=underlying_error)
                return

            # Don't raise RetriesExhaustedError unless retries are actually attempted
            try:
                await self._retry_event(event=event, retries_left=self._max_retries)
            except (self.RetriesExhaustedError, self.RetriesLeftError) as retry_error:
                # If the value for retries_left was invalid, we still want to handle it
                # the same way as if all retries were exhausted. The separate error is
                # for better traceability.
                log.warning(retry_error)
                if not self._enable_dlq:
                    # Its cause is the last attempt's error, which used up the retries
                    raise retry_error
                # The last attempt's error is the one that sent the event to the DLQ
                final_error = retry_error.__cause__
                if not isinstance(final_error, Exception):
                    final_error = underlying_error
                self._log_failure_for_dlq(event=event, exc=final_error)
                await self._publish_to_dlq(event=event, exc=final_error)

    def _extract_info(
        self, event: ConsumerEvent
    ) -> tuple[ExtractedEventInfo, list[str]]:
        """Convert the raw event to either ExtractedEventInfo or DLQEventInfo.

        Also extract the original topic name from the header if it's a retried event.
        Automatically extracting the original topic name from retried events prevents
        having to do that separately in every service. The DLQ case is more limited, so
        leave it up to any DLQ topic consumers to extract the value themselves.

        A key or value the deserializers could not decode is replaced by an ASCII key
        or a wrapper payload; the second element of the result lists what was wrong.
        """
        event_info = (
            DLQEventInfo(event)
            if self._using_dlq_protocol
            else ExtractedEventInfo(event)
        )
        if event_info.topic == self._retry_topic:
            # The event is being consumed by from the retry topic, so we expect the
            # original topic to be in the headers.
            event_info.topic = event_info.headers.pop(HeaderNames.ORIGINAL_TOPIC, "")

        problems: list[str] = []
        key: Any = event_info.key
        if isinstance(key, _UndecodableRecordPart):
            problems.append(key.error)
            raw_key = key.raw or b""
            event_info.key = raw_key.decode("ascii", errors="backslashreplace")[
                :_DLQ_HEADER_MAX_CHARS
            ]
        payload: Any = event_info.payload
        if isinstance(payload, _UndecodableRecordPart):
            problems.append(payload.error)
            event_info.payload = _wrap_undecodable_value(
                payload,
                max_bytes=self._max_message_size
                - _DLQ_ENVELOPE_BYTES
                - len(event_info.key),
            )
        return event_info, problems

    def _validate_extracted_info(self, event: ExtractedEventInfo):
        """Validate the extracted event info."""
        errors = []
        if not event.type_:
            errors.append("event type is empty")
        elif not event.type_.isascii():
            # escape it, as the type ends up in the log
            errors.append(f"event type {event.type_!r} is not ASCII")
        elif self._types_whitelist and event.type_ not in self._types_whitelist:
            errors.append(f"event type '{event.type_}' is not in the whitelist")

        # Check the topic field -- this happens after replacing 'retry' with og topic
        if event.topic == self._retry_topic:
            errors.append(
                f"{HeaderNames.ORIGINAL_TOPIC} header cannot be {self._retry_topic}."
                + f" Value: '{event.topic}'"
            )
        elif not event.topic:
            # only occurs if original_topic header is empty
            errors.append("topic is empty")
        elif not event.topic.isascii():
            # only occurs if original_topic header is not ASCII
            errors.append(f"topic {event.topic!r} is not ASCII")
        if errors:
            error = RuntimeError(", ".join(errors))
            raise error

    @staticmethod
    def _ensure_correlation_id(event: ExtractedEventInfo) -> UUID4:
        """Return the event's correlation ID, replacing a missing or invalid one.

        A replacement is written back into the headers, where a DLQ copy and the
        DLQ service read it.
        """
        found = event.headers.get(HeaderNames.CORRELATION_ID, "")
        try:
            return correlation_id_from_str(found)
        except InvalidCorrelationIdError:
            correlation_id = new_correlation_id()
            log.warning(
                "%s. Generated a new one: %s.",
                f"Invalid correlation ID {found[:100]!r}"
                if found
                else "No correlation ID header found",
                correlation_id,
            )
            event.headers[HeaderNames.CORRELATION_ID] = str(correlation_id)
            return correlation_id

    async def _handle_malformed_record(
        self,
        *,
        event: ConsumerEvent,
        event_info: ExtractedEventInfo,
        problems: list[str],
    ) -> None:
        """Publish a malformed record to the DLQ and commit, or raise if the DLQ is off.

        Retries are skipped, since decoding the same bytes again fails again.
        """
        error = self.MalformedRecordError(problems=problems)
        if not self._enable_dlq:
            log.critical(
                "Failed to decode event, and the DLQ is disabled. To skip it, move"
                + " the consumer group's offset past it. Topic=%s, partition=%s,"
                + " offset=%s, error: %s",
                event.topic,
                event.partition,
                event.offset,
                error,
            )
            raise error
        log.error(
            "Failed to decode event, sending it to the DLQ topic (%s)."
            + " Topic=%s, partition=%s, offset=%s, error: %s",
            self._dlq_topic,
            event.topic,
            event.partition,
            event.offset,
            error,
        )
        await self._publish_to_dlq(event=event_info, exc=error)
        await self._consumer.commit()

    async def _consume_event(self, event: ConsumerEvent) -> None:
        """Consume an event by passing it down to the translator via the protocol."""
        otel_extractor = AIOKafkaOtelContextExtractor()
        extracted_context = extract(
            event.headers,
            getter=otel_extractor,
        )
        with tracer.start_as_current_span(
            name="KafkaEventSubscriber._consume_event", context=extracted_context
        ):
            event_info, problems = self._extract_info(event)
            try:
                self._validate_extracted_info(event_info)
            except RuntimeError as err:
                log.info(
                    "Ignored event. Topic=%s, type=%s, key=%s, event_id=%s, errors: %s.",
                    event.topic,  # use actual topic, not event_info.topic
                    event_info.type_,
                    event_info.key,
                    event_info.event_id,
                    str(err),
                )  # ^ Depending on error, log arg(s) can be empty. Error will explain.

                # Always acknowledge event receipt for ignored events:
                await self._consumer.commit()
                return

            correlation_id = self._ensure_correlation_id(event_info)
            # Set before any DLQ publish, which needs a correlation ID in context
            async with set_correlation_id(correlation_id):
                if problems:
                    if not self._using_dlq_protocol:
                        await self._handle_malformed_record(
                            event=event, event_info=event_info, problems=problems
                        )
                        return
                    # A DLQ subscriber has no DLQ, so its translator gets the wrapper
                    log.warning(
                        "Passing malformed event to the translator. Topic=%s,"
                        + " partition=%s, offset=%s, errors: %s.",
                        event.topic,
                        event.partition,
                        event.offset,
                        "; ".join(problems),
                    )
                await self._pass_to_translator(event_info=event_info)

    async def _pass_to_translator(self, *, event_info: ExtractedEventInfo) -> None:
        """Hand the event to the translator and commit once it is handled."""
        try:
            log.info(
                "Consuming event. Topic=%s, type=%s, key=%s, event_id=%s.",
                event_info.topic,
                event_info.type_,
                event_info.key,
                event_info.event_id,
            )
            await self._handle_consumption(event=event_info)
        except Exception:
            # Errors only bubble up here if the DLQ isn't used
            log.critical(
                "Failed to process event. It was NOT placed in the DLQ topic (%s)."
                + " Topic=%s, type=%s, key=%s, event_id=%s.",
                self._dlq_topic if self._enable_dlq else "DLQ is disabled",
                event_info.topic,
                event_info.type_,
                event_info.key,
                event_info.event_id,
                exc_info=True,
            )
            raise
        else:
            # Only save consumed event offsets if it was successful or sent to DLQ
            await self._consumer.commit()

    async def run(self, forever: bool = True) -> None:
        """Start consuming events and passing them down to the translator.

        By default, this method blocks forever. However, you can set `forever`
        to `False` to make it return after handling one event.
        """
        if forever:
            async for event in self._consumer:
                await self._consume_event(event)
        else:
            event = await self._consumer.__anext__()
            await self._consume_event(event)
