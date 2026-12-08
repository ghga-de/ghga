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

"""Post-interrogation S3 bucket cleanup logic"""

import logging
from uuid import UUID

from dhfs.adapters.outbound.http import ConnectionFailedError
from dhfs.ports.outbound.central import CentralClientPort
from dhfs.ports.outbound.cleaner import S3CleanerPort
from dhfs.ports.outbound.s3 import S3ClientPort

log = logging.getLogger(__name__)

__all__ = ["S3Cleaner"]


def _is_canonical_uuid4(object_id: str) -> bool:
    """Return whether `object_id` is a UUID4 written in canonical lowercase form."""
    try:
        parsed = UUID(object_id)
    except ValueError:
        return False
    return parsed.version == 4 and str(parsed) == object_id


def _select_uuid4_object_ids(*, object_ids: list[str]) -> list[str]:
    """Return the object IDs that are canonical UUID4s, and log the others.

    The Central API rejects a whole request that holds any other ID, and it returns
    IDs in canonical form, so only those can be matched against its response.
    """
    selected_object_ids = []
    skipped_object_ids = []
    for object_id in object_ids:
        if _is_canonical_uuid4(object_id):
            selected_object_ids.append(object_id)
        else:
            skipped_object_ids.append(object_id)

    if skipped_object_ids:
        log.warning(
            "Skipping %i object(s) in the interrogation bucket whose IDs aren't"
            + " UUID4s. They are not removed.",
            len(skipped_object_ids),
            extra={"skipped_object_ids": skipped_object_ids},
        )
    return selected_object_ids


def _select_listed_object_ids(
    *, removable_object_ids: list[str], listed_object_ids: list[str]
) -> list[str]:
    """Return the removable object IDs that DHFS asked about, without duplicates,
    and log any extras returned by GHGA Central.
    """
    listed = set(listed_object_ids)
    unique_removable_object_ids = list(dict.fromkeys(removable_object_ids))
    unlisted_object_ids = [
        object_id
        for object_id in unique_removable_object_ids
        if object_id not in listed
    ]
    if unlisted_object_ids:
        log.warning(
            "The GHGA Central API named %i object ID(s) that DHFS didn't ask about."
            + " They are not removed.",
            len(unlisted_object_ids),
            extra={"unlisted_object_ids": unlisted_object_ids},
        )
    return [
        object_id for object_id in unique_removable_object_ids if object_id in listed
    ]


class S3Cleaner(S3CleanerPort):
    """Performs cleanup for the interrogation bucket"""

    def __init__(
        self,
        *,
        central_client: CentralClientPort,
        s3_client: S3ClientPort,
    ):
        self._central_client = central_client
        self._s3_client = s3_client

    async def scan_and_clean(self):  # noqa: C901, PLR0911
        """Get a list of all objects in the 'interrogation' bucket, then query the
        GHGA Central API and delete the listed objects which that API says may be
        deleted.

        Objects whose IDs aren't UUID4s are skipped, and so is any ID in the response
        that wasn't in the listing sent by DHFS.

        Raises:
        - S3CleanupError if some objects can't be deleted from the interrogation bucket.

        Can also raise underlying errors from the S3 client or the CentralClient.
        """
        try:
            listed_object_ids = (
                await self._s3_client.list_files_in_interrogation_bucket()
            )
        except Exception as err:
            log.error(
                "Cleanup failed because DHFS couldn't get a list of the object IDs"
                + " currently residing in the interrogation bucket. Error text: %s",
                err,
            )
            return

        if not listed_object_ids:
            log.info("No files to clean up, exiting.")
            return

        object_ids = _select_uuid4_object_ids(object_ids=listed_object_ids)
        if not object_ids:
            log.info("No files with UUID4 object IDs to clean up, exiting.")
            return

        try:
            removable_objects = await self._central_client.get_removable_files(
                object_ids=object_ids
            )
        except ConnectionFailedError as err:
            log.error("Unable to reach the GHGA Central API (%s).", str(err))
            return
        except CentralClientPort.CentralAPIError as err:
            log.error("The GHGA Central API returned an error response: %s", err)
            return
        except CentralClientPort.ResponseFormatError as err:
            log.error(
                "The GHGA Central API returned an unrecognized response format: %s", err
            )
            return
        except Exception as err:
            log.error("Failed to determine which objects can be removed: %s", err)
            return

        # Only delete objects that DHFS knew about (i.e. no bonus deletions from FIS)
        removable_objects = _select_listed_object_ids(
            removable_object_ids=removable_objects, listed_object_ids=object_ids
        )
        if not removable_objects:
            log.info("No files marked for removal, exiting.")
            return

        # Track deletion results
        deleted_count = 0
        failed_deletions = []

        for object_id in removable_objects:
            try:
                await self._s3_client.remove_file(object_id=object_id)
            except Exception:
                failed_deletions.append(object_id)
            else:
                deleted_count += 1

        log.info(
            "Cleanup completed%s: %d file(s) deleted successfully, %d failed.",
            " with errors" if failed_deletions else "",
            deleted_count,
            len(failed_deletions),
            extra=(
                {"objects_unable_to_delete": failed_deletions}
                if failed_deletions
                else {}
            ),
        )
