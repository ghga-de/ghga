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

"""Exceptions raised when amending a submission or submitting one with legacy
accessions.
"""


class AmendmentAbortedError(Exception):
    """Raised when the user declined to apply an amendment."""

    def __init__(self):
        super().__init__("Amendment aborted. Nothing was changed.")


class AmendmentStatusError(Exception):
    """Raised when a submission cannot be amended because of its status."""

    def __init__(self, *, submission_id: str, current_status: str):
        super().__init__(
            f"The submission '{submission_id}' has the status '{current_status}' but"
            " must be 'completed' to be amended."
        )


class StudyAccessionMissingError(Exception):
    """Raised when the stored accession map of a submission holds no study accession,
    so there is none for the new accessions to derive from.
    """

    def __init__(self, *, submission_id: str):
        super().__init__(
            f"The accession map of the submission '{submission_id}' holds no study"
            " accession, so the submission cannot be amended."
        )


class AccessionNotLegacyError(Exception):
    """Raised when the study accession of a submission is not a legacy accession, since
    only submissions accessioned before study PIDs can be amended.
    """

    def __init__(self, *, submission_id: str, study_accession: str):
        super().__init__(
            f"The study accession '{study_accession}' of the submission"
            f" '{submission_id}' is not a legacy accession, so the submission cannot be"
            " amended."
        )


class StudyAccessionNotLegacyError(Exception):
    """Raised when the study accession given for a new submission with legacy
    accessions is not a legacy accession.
    """

    def __init__(self, *, study_accession: str, study_prefix: str):
        super().__init__(
            f"The study accession '{study_accession}' is not a legacy study accession,"
            f" which is '{study_prefix}' and 14 digits. Nothing was submitted."
        )


class StudyAccessionInUseError(Exception):
    """Raised when the study accession given for a new submission with legacy
    accessions is already the study accession of a stored submission.
    """

    def __init__(self, *, study_accession: str, submission_id: str):
        super().__init__(
            f"The study accession '{study_accession}' is already used by submission"
            f" '{submission_id}', so it cannot be reused. Nothing was submitted."
        )
