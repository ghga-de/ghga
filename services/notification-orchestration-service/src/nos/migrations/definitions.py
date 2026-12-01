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

"""Database migration logic for NOS"""

from ghga_event_schemas.pydantic_ import AccessRequestDetails, User
from hexkit.providers.mongodb.migrations import (
    Document,
    MigrationDefinition,
    Reversible,
)
from hexkit.providers.mongodb.migrations.helpers import convert_uuids_and_datetimes_v6


class V2Migration(MigrationDefinition, Reversible):
    """Update the stored data to have native-typed UUIDs and datetimes.

    This includes the User data and Access Request data.
    This can be reversed by converting the UUIDs and datetimes back to strings.
    """

    version = 2

    async def apply(self):
        """Perform the migration."""
        convert_access_requests = convert_uuids_and_datetimes_v6(
            uuid_fields=["_id", "user_id"], date_fields=["access_starts", "access_ends"]
        )

        convert_users = convert_uuids_and_datetimes_v6(uuid_fields=["_id"])

        async with self.auto_finalize(
            coll_names=["accessRequests", "users"], copy_indexes=True
        ):
            await self.migrate_docs_in_collection(
                coll_name="accessRequests",
                change_function=convert_access_requests,
                validation_model=AccessRequestDetails,
                id_field="id",
            )
            await self.migrate_docs_in_collection(
                coll_name="users",
                change_function=convert_users,
                validation_model=User,
                id_field="user_id",
            )

    async def unapply(self):
        """Revert the migration."""

        async def revert_access_requests(doc: Document) -> Document:
            """Convert Access Request documents back to string UUIDs and isoformat datetimes."""
            for field in ["_id", "user_id"]:
                doc[field] = str(doc[field])
            for field in ["access_starts", "access_ends"]:
                doc[field] = doc[field].isoformat()
            return doc

        async def revert_users(doc: Document) -> Document:
            """Convert User documents back to string UUIDs."""
            doc["_id"] = str(doc["_id"])
            return doc

        async with self.auto_finalize(
            coll_names=["accessRequests", "users"], copy_indexes=True
        ):
            # Don't provide validation models here
            await self.migrate_docs_in_collection(
                coll_name="accessRequests",
                change_function=revert_access_requests,
            )
            await self.migrate_docs_in_collection(
                coll_name="users",
                change_function=revert_users,
            )


class V3Migration(MigrationDefinition, Reversible):
    """Rename the request text and add the fields the model has gained since V2.

    Affected data:
    - Collection: `accessRequests`:
      - `request_text` -> `note_to_dac`
      - `contact_email`: added as None where missing
      - `iva_id`: added as None
      - `form`: added as None
    """

    version = 3

    async def apply(self):
        """Apply the migration"""

        async def _convert_doc(doc: Document) -> Document:
            """Rename the request text and add the missing fields as None.

            A document that is already in the new shape is left as it is.
            """
            if ("request_text" in doc) == ("note_to_dac" in doc):
                raise ValueError(
                    f"Access request {doc['_id']} must have either 'request_text',"
                    " as stored before this migration, or 'note_to_dac'."
                )
            if "request_text" in doc:
                doc["note_to_dac"] = doc.pop("request_text")
            # Documents stored before the event carried a contact email lack the field
            for field in ("contact_email", "iva_id", "form"):
                doc.setdefault(field, None)
            return doc

        async with self.auto_finalize(coll_names=["accessRequests"], copy_indexes=True):
            await self.migrate_docs_in_collection(
                coll_name="accessRequests",
                change_function=_convert_doc,
                validation_model=AccessRequestDetails,
                id_field="id",
            )

    async def unapply(self):
        """Revert the migration, which drops the IVA and the form of new requests"""

        async def _revert_doc(doc: Document) -> Document:
            """Restore the request text, which was required, and drop IVA and form.

            The contact email stays, since V2 documents can have it.
            """
            if "note_to_dac" in doc:
                doc["request_text"] = doc.pop("note_to_dac") or ""
            doc.pop("iva_id", None)
            doc.pop("form", None)
            return doc

        async with self.auto_finalize(coll_names=["accessRequests"], copy_indexes=True):
            await self.migrate_docs_in_collection(
                coll_name="accessRequests",
                change_function=_revert_doc,
            )
