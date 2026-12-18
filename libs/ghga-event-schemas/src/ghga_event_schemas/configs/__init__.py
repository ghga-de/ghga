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

"""Standardized topic/type configurations for Kafka events"""

from .stateful import (
    AccessRequestEventsConfig,
    ArtifactEventsConfig,
    DatasetEventsConfig,
    FileAccessionMappingEventsConfig,
    FileUploadBoxEventsConfig,
    FileUploadEventsConfig,
    ResearchDataUploadBoxEventsConfig,
    ResourceEventsConfig,
    UploadBoxPriorityEventsConfig,
    UserEventsConfig,
)
from .stateless import (
    AuditEventsConfig,
    ContactEmailCodeEventsConfig,
    DownloadServedEventsConfig,
    FileDeletedEventsConfig,
    FileDeletionRequestEventsConfig,
    FileInternallyRegisteredEventsConfig,
    FileInterrogationFailureEventsConfig,
    FileInterrogationSuccessEventsConfig,
    FileMetadataEventsConfig,
    FileRegisteredForDownloadEventsConfig,
    FileStagedEventsConfig,
    FileStagingRequestedEventsConfig,
    FileUploadReceivedEventsConfig,
    IvaChangeEventsConfig,
    NotificationEventsConfig,
    SecondFactorRecreatedEventsConfig,
)

__all__ = [
    "AccessRequestEventsConfig",
    "ArtifactEventsConfig",
    "AuditEventsConfig",
    "ContactEmailCodeEventsConfig",
    "DatasetEventsConfig",
    "DownloadServedEventsConfig",
    "FileAccessionMappingEventsConfig",
    "FileDeletedEventsConfig",
    "FileDeletionRequestEventsConfig",
    "FileInternallyRegisteredEventsConfig",
    "FileInterrogationFailureEventsConfig",
    "FileInterrogationSuccessEventsConfig",
    "FileMetadataEventsConfig",
    "FileRegisteredForDownloadEventsConfig",
    "FileStagedEventsConfig",
    "FileStagingRequestedEventsConfig",
    "FileUploadBoxEventsConfig",
    "FileUploadEventsConfig",
    "FileUploadReceivedEventsConfig",
    "IvaChangeEventsConfig",
    "NotificationEventsConfig",
    "ResearchDataUploadBoxEventsConfig",
    "ResourceEventsConfig",
    "SecondFactorRecreatedEventsConfig",
    "UploadBoxPriorityEventsConfig",
    "UserEventsConfig",
]
