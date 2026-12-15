# Copyright 2021 - 2024 Universität Tübingen, DKFZ, EMBL, and Universität zu Köln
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

"""Fixture for testing code that uses the S3ObjectStorage provider."""

from typing import Any

import boto3
from pytest import fixture

from fixtures.config import Config, S3StorageConfig
from fixtures.http_client import HttpClient
from fixtures.state_manager import StateManager

__all__ = ["S3Fixture", "s3_fixture"]

DELETION_TIMEOUT = 60


class S3Fixture(StateManager):
    """Fixture for managing S3 resources"""

    def __init__(self, config: Config, http: HttpClient):
        self.config = config
        self.http = http

    config: Config

    def get_storage_config(self, storage_name: str):
        """Get the configuration for the given storage name.

        The storage name is used in test scenarios to refer to the
        configured storage node. The name might be different from the
        actual alias of the storage node. The test bed relies on two
        storage names: 'primary' and 'secondary'.
        """
        assert storage_name in [
            "primary",
            "secondary",
        ], f"Invalid storage name: {storage_name}"
        storage_config = getattr(self.config.object_storages, storage_name)
        assert storage_config, f"Storage config for storage '{storage_name}' not found"
        return storage_config

    def does_object_exist(
        self, bucket: str, object_id: str, storage_alias: str
    ) -> bool:
        """Check if an object exists in a bucket."""
        url = f"{self.config.sms_url}/objects/{storage_alias}/{bucket}/{object_id}"
        response = self.http.get(url, headers=self.auth_headers)
        # The answer is the boolean in the body: the state management service reports
        # a missing object with 200 and `false`, and keeps 404 for an unknown storage
        # alias or bucket, which is a broken test rather than an absent object.
        assert response.status_code == 200, f"{response.status_code}: {response.text}"
        return response.json() is True

    def put_object(
        self, *, storage: S3StorageConfig, bucket_id: str, object_id: str
    ) -> None:
        """Write a 1-byte object straight to the S3 endpoint of the given storage.

        The state management service can't write objects, so this uses the storage's
        own credentials, as hexkit's S3ObjectStorage does.
        """
        credentials = storage.credentials
        client = boto3.client(
            service_name="s3",
            endpoint_url=credentials.s3_endpoint_url,
            aws_access_key_id=credentials.s3_access_key_id,
            aws_secret_access_key=credentials.s3_secret_access_key.get_secret_value(),
        )
        client.put_object(Bucket=bucket_id, Key=object_id, Body=b"\0")

    def list_objects(self, bucket: str, storage_alias: str) -> list[str]:
        """List all objects in the specified bucket."""
        url = f"{self.config.sms_url}/objects/{storage_alias}/{bucket}"
        response = self.http.get(url, headers=self.auth_headers)
        assert response.status_code == 200
        objects = response.json()
        assert isinstance(objects, list)
        return objects

    def empty_buckets(
        self,
        storages: S3StorageConfig | list[S3StorageConfig] | None = None,
        buckets: str | list[str] | None = None,
    ) -> None:
        """Empty the given bucket(s) in given storage alias(es)."""
        if isinstance(storages, S3StorageConfig):
            storages = [storages]

        if storages is None:
            storages = [
                self.get_storage_config("primary"),
                self.get_storage_config("secondary"),
            ]

        if isinstance(buckets, str):
            buckets = [buckets]

        for storage in storages:
            buckets_to_delete = buckets if buckets else list(storage.buckets)
            for bucket_id in buckets_to_delete:
                url = (
                    f"{self.config.sms_url}/objects/{storage.storage_alias}/{bucket_id}"
                )
                response = self.http.delete(
                    url, headers=self.auth_headers, timeout=DELETION_TIMEOUT
                )
                assert response.status_code == 204, (
                    f"Failed to delete objects in {storage.storage_alias}.{bucket_id}: {response.text}"
                )


@fixture(name="s3", scope="session")
def s3_fixture(config: Config, http: HttpClient) -> S3Fixture:
    """Pytest fixture for tests depending on the S3ObjectStorage."""
    return S3Fixture(config=config, http=http)
