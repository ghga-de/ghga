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

"""Answers to the access request form for use in tests."""

from copy import deepcopy
from typing import Any

__all__ = ["FULL_FORM", "MINIMAL_FORM", "form_with"]

# A complete form that triggers every follow-up question
FULL_FORM: dict[str, Any] = {
    "version": 1,
    "requester": {
        "institution": {
            "name": "German Cancer Research Center",
            "ror_id": "https://ror.org/04cdgtt98",
        },
        "department": "Division of Genome Research",
        "street": "Im Neuenheimer Feld 280",
        "postcode": "69120",
        "city": "Heidelberg",
        "country": "DE",
        "is_responsible_investigator": False,
        "responsible_investigator": {
            "name": "Prof. Dr. Erika Example",
            "email": "erika.example@uni-example.de",
        },
        "orcid": "0000-0002-1825-0097",
    },
    "project": {
        "title": "Germline variants and response to neoadjuvant chemotherapy",
        "aims": "Find germline variants associated with complete response.",
        "cohort": "Whole genomes of 500 patients with breast cancer.",
        "analysis": "Association tests and a polygenic score, results published.",
        "keywords": ["breast cancer", "germline variants", "polygenic score"],
        "lay_summary": "We look for inherited differences that change how tumours"
        " respond to chemotherapy.",
        "publication_consent": True,
        "purpose": "DS",
        "disease": "breast cancer (MONDO:0007254)",
        "commercial": False,
    },
    "ethics": {
        "status": "approved",
        "committee": "Ethics Committee of the Medical Faculty Heidelberg",
        "approval_date": "2026-03-14T23:00:00Z",
        "reference": "S-123/2026",
    },
    "data_handling": {
        "location": "cloud",
        "cloud_provider": "de.NBI Cloud",
        "cloud_region": "Heidelberg",
        "environment": "Encrypted virtual machine with 64 cores and 512 GB RAM.",
        "security_confirmed": True,
        "has_data_protection_concept": True,
        "dpo": {"name": "Dr. Data Protector", "email": "dpo@uni-example.de"},
        "it_security": {"name": "IT Security Team", "email": "it@uni-example.de"},
    },
}

# A complete form that triggers no follow-up question and leaves out what is optional
MINIMAL_FORM: dict[str, Any] = {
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
        "cohort": "Some cohort.",
        "analysis": "Some analysis.",
        "lay_summary": "Some summary.",
        "publication_consent": False,
        "purpose": "HMB",
        "commercial": False,
    },
    "ethics": {"status": "applied"},
    "data_handling": {
        "location": "hpc",
        "environment": "Institutional HPC cluster.",
        "security_confirmed": True,
        "has_data_protection_concept": False,
        "dpo": {"name": "Dr. Data Protector", "email": "dpo@uni-example.de"},
        "it_security": {"email": "it@uni-example.de"},
    },
}


def form_with(form: dict[str, Any], section: str, **changes: Any) -> dict[str, Any]:
    """Get a copy of the form with the given answers in one section changed.

    An answer given as None is removed from the section.
    """
    form = deepcopy(form)
    answers = form[section]
    for key, value in changes.items():
        if value is None:
            answers.pop(key, None)
        else:
            answers[key] = value
    return form
