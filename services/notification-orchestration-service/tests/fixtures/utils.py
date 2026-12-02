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

"""Utils for Fixture handling."""

from datetime import timedelta
from pathlib import Path
from uuid import uuid4

from pydantic import UUID4

from ghga_event_schemas.pydantic_ import AccessRequestDetails, AccessRequestForm
from hexkit.utils import now_utc_ms_prec

BASE_DIR = Path(__file__).parent.resolve()

DATASET_ID = "dataset1"

ACCESS_REQUEST_ID = uuid4()


def make_access_request(
    user_id: UUID4,
    status: str = "pending",
    request_id: UUID4 | None = None,
    contact_email: str | None = None,
) -> AccessRequestDetails:
    """Succinctly create the payload for an access request event."""
    start = now_utc_ms_prec()
    end = start + timedelta(days=180)
    return AccessRequestDetails(
        id=request_id or ACCESS_REQUEST_ID,
        user_id=user_id,
        dataset_id=DATASET_ID,
        dataset_title="A Great Dataset",
        dataset_description="Some Dataset",
        contact_email=contact_email,
        dac_alias="Some DAC",
        dac_email="dac@some.org",
        status=status,
        request_text="Please grant me access to this data.",
        note_to_requester="Thank you",
        access_starts=start,
        access_ends=end,
        ticket_id="123456",
    )


# A form with every optional and follow-up answer given
FULL_FORM = AccessRequestForm.model_validate(
    {
        "requester": {
            "institution": {
                "name": "Example University",
                "ror_id": "https://ror.org/04cdgtt98",
            },
            "department": "Department of Genomics",
            "street": "Example Street 1",
            "postcode": "12345",
            "city": "Example City",
            "country": "DE",
            "is_responsible_investigator": False,
            "responsible_investigator": {
                "name": "Prof. Jane Lead",
                "email": "lead@example.org",
            },
            "orcid": "0000-0002-1825-0097",
        },
        "project": {
            "title": "Rare variants in early-onset disease",
            "aims": "Find rare variants.\nCompare them with controls.",
            "analysis": "Variant calling and burden tests.",
            "keywords": ["rare disease", "WGS"],
            "lay_summary": "We look for rare changes in the genome.",
            "publication_consent": True,
            "purpose": "DS",
            "disease": "Early-onset epilepsy",
            "purpose_details": "Also a replication of an earlier family study.",
            "commercial": False,
        },
        "ethics": {
            "status": "approved",
            "committee": "Ethics Committee of Example University",
            # The start of 15 March 2026 in Europe/Berlin
            "approval_date": "2026-03-14T23:00:00Z",
            "reference": "S-123/2026",
        },
        "data_handling": {
            "location": "cloud",
            "cloud_provider": "Example Cloud",
            "cloud_region": "eu-central-1",
            "environment": "A dedicated, encrypted project space.",
            "security_confirmed": True,
            "has_data_protection_concept": True,
            "dpo": {"name": "Dr. Data Protector", "email": "dpo@example.org"},
            "it_security": {"name": "IT Security Team", "email": "it@example.org"},
        },
    }
)

# A form with no optional answers and no follow-up answers
MINIMAL_FORM = AccessRequestForm.model_validate(
    {
        "requester": {
            "institution": {"name": "Example University"},
            "street": "Example Street 1",
            "postcode": "12345",
            "city": "Example City",
            "country": "DE",
            "is_responsible_investigator": True,
        },
        "project": {
            "title": "A project",
            "aims": "Some aims.",
            "analysis": "Some analysis.",
            "lay_summary": "Some summary.",
            "publication_consent": False,
            "purpose": "HMB",
            "commercial": True,
        },
        "ethics": {"status": "applied"},
        "data_handling": {
            "location": "hpc",
            "environment": "Institutional HPC cluster.",
            "security_confirmed": True,
            "has_data_protection_concept": False,
            "dpo": {"name": "Dr. Data Protector", "email": "dpo@example.org"},
            "it_security": {"email": "it@example.org"},
        },
    }
)
