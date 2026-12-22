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

"""The configuration for the test app."""

from pathlib import Path

from hexkit.config import config_from_yaml
from hexkit.providers.s3 import S3Config
from pydantic import BaseModel, Field, model_validator
from pydantic_settings import BaseSettings


class Buckets(BaseModel):
    """Configuration for S3 bucket IDs."""

    inbox: str
    outbox: str
    staging: str
    permanent: str

    def __iter__(self):
        """Allow iteration over all bucket IDs."""
        return iter([self.inbox, self.outbox, self.staging, self.permanent])


class S3StorageConfig(BaseModel):
    """Configuration for an S3 object storage."""

    storage_alias: str
    credentials: S3Config
    buckets: Buckets


class ObjectStoragesConfig(BaseModel):
    """Configuration for multiple S3 object storages."""

    primary: S3StorageConfig
    secondary: S3StorageConfig


@config_from_yaml(prefix="tb")
class Config(BaseSettings):
    """Config class for the test app."""

    # operation modes
    black_box_mode: bool = Field(False, description="set to True for black-box testing")
    keep_state_in_db: bool = Field(
        True, description="set to True for saving state permanently"
    )

    # directories
    base_dir: Path = Path(__file__).parent.parent
    data_dir: Path = base_dir / "example_data"
    test_dir: Path = base_dir / "test_data"

    # constants used in testing
    upload_part_size: int = 1024
    download_part_size: int = 8589934592
    default_file_size: int = 20 * upload_part_size**2

    # databases that shall be dropped when running from scratch
    service_db_names: list[str] = [
        "ars",
        "auth",
        "dcs",
        "ifrs",
        "metldata",
        "ucs",
        "wps",
        "mass",
        "nos",
        "ns",
        "fis",
        "dins",
        "pcs",
        "dlq",
        "rts",
        "ucs",
        "rs",
    ]

    object_storages: ObjectStoragesConfig = ObjectStoragesConfig(
        **{
            "primary": {
                "storage_alias": "primary",
                "credentials": {
                    "s3_endpoint_url": "http://localstack-1:4566",
                    "s3_access_key_id": "testbed-key",
                    "s3_secret_access_key": "testbed-secret",
                },
                "buckets": {
                    "inbox": "hub1-inbox",
                    "outbox": "hub1-outbox",
                    "staging": "hub1-interrogations",
                    "permanent": "hub1-permanent",
                },
            },
            "secondary": {
                "storage_alias": "secondary",
                "credentials": {
                    "s3_endpoint_url": "http://localstack-2:4566",
                    "s3_access_key_id": "testbed-key",
                    "s3_secret_access_key": "testbed-secret",
                },
                "buckets": {
                    "inbox": "hub2-inbox",
                    "outbox": "hub2-outbox",
                    "staging": "hub2-interrogations",
                    "permanent": "hub2-permanent",
                },
            },
        }
    )

    object_id: str = "testbed-event-object"

    # external base URL
    external_base_url: str = "https://local.ghga.de/api"
    external_apis: list[str] = [
        "wkvs",
        "dcs",
        "fis",
        "metldata",
        "ars",
        "ums",
        "wps",
        "mass",
        "mail",
        "op",
        "sms",
        "dins",
        "pcs",
        "dlq",
        "rts",
        "rs",
    ]

    # internal APIs
    internal_apis: list[str] = ["ekss", "auth_adapter", "ucs"]

    # auth
    auth_key_file: Path = Path(__file__).parent.parent / ".devcontainer/auth.env"
    auth_adapter_url: str = "auth"
    api_ext_path: str = ""
    auth_basic: str = ""  # for Basic Authentication
    upload_token: str = ""  # simple token for uploading metadata
    state_management_token: str = ""  # simple token for state management service
    purge_controller_token: str = ""  # simple token for purge controller service
    dlq_token: str = ""  # simple token for dlq service
    totp_digits: int = 6
    totp_algorithm: str = "sha1"
    totp_interval: int = 30
    totp_max_failed_attempts: int = 3
    totp_tolerance: int = 1
    max_ivas: int = 5

    # wkvs
    wkvs_url: str = "wkvs"
    # the key the Connector checks the WKVS signature with; empty for its built-in key
    wkvs_public_key: str = ""

    # connector
    user_private_crypt4gh_key: str
    user_public_crypt4gh_key: str

    # dskit
    dsk_token_path: Path = Path.home() / ".ghga_data_steward_token.txt"

    # file ingest
    fis_url: str = "fis"
    fis_pubkey: str
    fis_db_name: str = "fis"
    fis_files_collection: str = "files"
    fis_reports_collection: str = "reports"
    fis_object_ledger_collection: str = "objectLedger"
    fis_priority_collection: str = "uploadBoxPriority"

    # metldata
    metldata_db_name: str = "metldata"
    metldata_url: str = "metldata"

    # ars
    ars_db_name: str = "ars"
    ars_access_requests_collection: str = "accessRequests"
    ars_contact_emails_collection: str = "contactEmails"
    ars_contact_email_codes_collection: str = "contactEmailCodes"
    ars_sent_contact_email_codes_collection: str = "sentContactEmailCodes"
    ars_url: str = "ars"

    # ums
    ums_db_name: str = "auth"
    ums_users_collection: str = "users"
    ums_claims_collection: str = "claims"
    ums_user_tokens_collection: str = "user_tokens"
    ums_user_ivas_collection: str = "ivas"
    ums_url: str = "auth"

    # wps
    wps_db_name: str = "wps"
    wps_url: str = "wps"
    wps_rdub_collection: str = "uploadBoxes"

    # ifrs
    ifrs_db_name: str = "ifrs"
    ifrs_metadata_collection: str = "file_metadata"

    # pcs
    pcs_db_name: str = "pcs"
    pcs_file_deletion_event_collection: str = "pcsPersistedEvents"
    pcs_url: str = "pcs"

    # mass
    mass_url: str = "mass"

    # notification orchestration
    nos_db_name: str = "nos"

    # notifications
    mail_url: str = "http://mailpit:8025"

    # test OP
    op_url: str = "op.test"
    op_issuer: str = "https://test-aai.ghga.dev"

    # ekss
    ekss_url: str = "ekss"

    # dcs
    dcs_url: str = "dcs"
    dcs_db_name: str = "dcs"
    dcs_objects_collection: str = "drs_objects"

    # data portal ui
    data_portal_url: str = "https://local.ghga.de"

    # vault
    vault_path: str = "testing"

    # sms
    sms_url: str = "sms"

    # the cluster context in which DHFS steps run commands in the DHFS deployments
    kube_context: str = "kind-ghga"

    # dins
    dins_url: str = "dins"
    dins_db_name: str = "dins"
    dins_metadata_collection: str = "file_information"
    dins_file_accessions_collection: str = "datasetFileAccessions"

    # event topics
    file_interrogations_topic: str = "interrogations"

    # dlq
    dlq_url: str = "dlq"
    dlq_topic: str = "dlq"
    dlq_db_name: str = "dlqs"
    dlq_events_collection: str = "dlqEvents"

    # rts
    rts_url: str = "rts"
    rts_db_name: str = "rts"
    rts_expected_files: dict = {
        "DS_A": "DS_A-downloaded.xlsx",
    }

    dataset_change_topic: str = "metadata-datasets"
    dataset_upserted_type: str = "dataset_upserted"
    file_deletion_request_topic: str = "purges"
    file_deletion_request_type: str = "file_deletion_requested"
    access_request_topic: str = "access-requests"
    access_request_created_type: str = "upserted"
    resource_change_topic: str = "searchable-resources"
    resource_change_type: str = "searchable_resource_upserted"
    notification_topic: str = "notifications"
    email_notification_type: str = "email_notification"

    service_short_names: dict[str, str] = {
        "work package service": "wps",
        "dataset information service": "dins",
        "download controller service": "dcs",
        "internal file registry service": "ifrs",
        "notification orchestration service": "nos",
        "notification service": "ns",
        "metadata artifact search service": "mass",
    }

    # upload-controller
    ucs_db_name: str = "ucs"
    ucs_url: str = "ucs"
    ucs_fub_collection: str = "fileUploadBoxes"
    ucs_file_uploads_collection: str = "fileUploads"

    # upload-orchestration
    rs_db_name: str = "rs"
    rs_url: str = "rs"
    rs_mappings_collection: str = "fileAccessions"
    rs_rdub_collection: str = "researchDataUploadBoxes"

    # lox24 mock server
    lox24_mock_url: str = "http://lox24-mock:8080"

    @model_validator(mode="after")
    def check_operation_modes(self):
        """Check that operation modes are not conflicting."""
        if not self.black_box_mode and self.auth_basic:
            error = "Basic auth must only be used with API gateway"
            raise ValueError(f"Check operation modes: {error}")
        return self

    @model_validator(mode="after")
    def add_external_base_url(self):
        """Add base URL to all APIs.

        This allows the URLs to be specified as paths relative to the external base URL
        to avoid repetition in the external mode configuration.
        """
        base_url = self.external_base_url
        apis = self.external_apis + self.internal_apis
        if base_url and apis:
            if not base_url.startswith(("http://", "https://")):
                raise ValueError("External base URL must be absolute")
            base_url = base_url.rstrip("/")

            for api in apis:
                attr = f"{api}_url"
                try:
                    url = getattr(self, attr)
                    if not url:
                        raise KeyError("URL is empty")
                except KeyError as error:
                    raise ValueError(f"Missing value for {attr}") from error
                if "://" not in url:
                    url = base_url + "/" + url.lstrip("/")
                    # instance already frozen, can only be changed via dict
                    self.__dict__[attr] = url
        return self
