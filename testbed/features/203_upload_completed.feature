@upload
Feature: 203 Upload Completed
  As a user, I can complete the upload and archive files

  Scenario: Starting upload completion
    Given the session store is empty
    And I am logged in as "Data Steward"
    And I am authenticated as "Data Steward"

  Scenario Outline: Submitting the file accession mapping

    When "Data Steward" retrieves the research data upload boxes for "<storage>" storage
    Then the research data upload box state is "locked"

    When files in "<storage>" storage from the "<dataset>" dataset mapped to the "<study>"
    And "Data Steward" submits the mapping for "<study>" files in "<storage>" storage
    Then the response status code is "204"

    Examples:
      | storage   | dataset | study   |
      | primary   | DS_A    | STUDY_A |
      | secondary | DS_B    | STUDY_B |

  @kubectl
  Scenario Outline: Cleanup keeps the objects of files not yet archived

    When "Data Steward" retrieves the list of files uploaded to the box for "<storage>" storage
    Then all files uploaded to "<storage>" are "interrogated"

    When DHFS cleans up "<storage>" storage
    Then all files uploaded to "<storage>" are still in the "staging" bucket

    Examples:
      | storage   |
      | primary   |
      | secondary |

  Scenario Outline: Archiving the files

    When "Data Steward" retrieves the research data upload boxes for "<storage>" storage
    Then the research data upload box state is "locked"

    When "Data Steward" archives the data upload box for "<storage>" storage
    Then the response status code is "204"

    When "Data Steward" retrieves the list of files uploaded to the box for "<storage>" storage
    Then all files uploaded to "<storage>" are "archived"

    When "Data Steward" retrieves the research data upload boxes for "<storage>" storage
    Then the research data upload box state is "archived"
    And the "<storage>" upload box is no longer in the priority list

    Examples:
      | storage   |
      | primary   |
      | secondary |

  @kubectl
  Scenario Outline: Cleanup removes the objects of archived files

    Given FIS holds all files uploaded to "<storage>" as archived
    When DHFS cleans up "<storage>" storage
    Then all files uploaded to "<storage>" are gone from the "staging" bucket

    Examples:
      | storage   |
      | primary   |
      | secondary |

  Scenario: Reviewing the storage overview

    When "Data Steward" retrieves the storage overview
    Then the response status code is "200"
    And the storage overview matches the uploaded files of each storage
