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

"""MongoDB adapter for listing FileUploads."""

from pydantic import UUID4
from pymongo import AsyncMongoClient

from hexkit.providers.mongokafka import document_to_dto
from ucs.core.models import FileUpload
from ucs.ports.outbound.dao import FileUploadListerPort

CHECKSUM_FIELDS = ("encrypted_parts_md5", "encrypted_parts_sha256")


class MongoDbFileUploadLister(FileUploadListerPort):
    """Lists FileUploads with a plain MongoDB query.

    This bypasses the hexkit DAO, which has no projection: it would load the part
    checksum lists of every FileUpload on the page, up to about 1.2 MB per file.
    """

    def __init__(self, *, client: AsyncMongoClient, db_name: str, collection_name: str):
        self._collection = client[db_name][collection_name]

    async def list_box_uploads(
        self,
        *,
        box_id: UUID4,
        skip: int,
        limit: int | None,
        sort: list[str],
        with_checksums: bool,
    ) -> tuple[list[FileUpload], int]:
        """Return a page of the box's FileUploads, and how many the box holds.

        Deleted FileUploads need no filter: the outbox DAO keeps each as a document
        with only its ID and outbox metadata, so `box_id` does not match it.
        """
        filter_ = {"box_id": box_id}
        total_count = await self._collection.count_documents(filter_)
        if limit == 0:
            return [], total_count

        projection = None if with_checksums else dict.fromkeys(CHECKSUM_FIELDS, False)
        cursor = self._collection.find(
            filter_,
            projection=projection,
            sort=[_sort_key(spec) for spec in sort],
            skip=skip,
            limit=limit or 0,  # MongoDB reads 0 as no limit
        )
        file_uploads = [
            document_to_dto(document, id_field="id", dto_model=FileUpload)
            async for document in cursor
        ]
        return file_uploads, total_count


def _sort_key(spec: str) -> tuple[str, int]:
    """Translate a sort spec such as "-alias" into a MongoDB sort key."""
    field = spec.removeprefix("-")
    return ("_id" if field == "id" else field, 1 if field == spec else -1)
