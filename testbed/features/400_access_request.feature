@download @ars
Feature: 320 Access Request
  As a user, I can ask for access request to a given dataset.

  Scenario: Starting access request tests
    Given we have the state "metadata has been loaded into the system"
    And the session store is empty
    And the claims repository is empty
    And no access requests have been made yet
    And no notification has been sent yet

  Scenario: Requesting access to the dataset A

    Given I am logged in as "Dr. John Doe"
    And I am authenticated as "Dr. John Doe"

    When "Dr. John Doe" requests access to the test dataset "DS_A"
    Then the response status code is "201"
    And "Access Request To DAC" email was sent to "Data Access Committee"
    And the email has "Dr. John Doe" in copy and the helpdesk in blind copy and as reply address
    And the email lists the form answers

  Scenario: Requesting access to the dataset B

    When "Dr. John Doe" requests access to the test dataset "DS_B"
    Then the response status code is "201"
    And "Access Request To DAC" email was sent to "Data Access Committee"
    And the email has "Dr. John Doe" in copy and the helpdesk in blind copy and as reply address
    # NOS would have sent the emails for dataset A before the request for dataset B
    And no "Access Request Created" email was sent
    And no "Access Request Registered" email was sent

  Scenario: Viewing the pending access requests

    Given I am logged in as "Data Steward"
    And I am authenticated as "Data Steward"

    When "Data Steward" fetches the list of access requests for "all"
    Then the response status code is "200"

    And there is one request for test dataset "DS_A" from "Dr. John Doe"
    And the "status" of the request for dataset "DS_A" is "pending"
    And the request for dataset "DS_A" holds the form answers

    And there is one request for test dataset "DS_B" from "Dr. John Doe"
    And the "status" of the request for dataset "DS_B" is "pending"

  Scenario: Updating an access request

    When "Data Steward" fetches the list of access requests for "DS_B"
    Then there is one request for test dataset "DS_B" from "Dr. John Doe"
    When "Data Steward" updates "ticket id" of the request to "1357246"
    Then the response status code is "204"

    When "Data Steward" fetches the list of access requests for "DS_B"
    Then there is one request for test dataset "DS_B" from "Dr. John Doe"
    And the "ticket id" of the request for dataset "DS_B" is "1357246"

  Scenario: Sending a verification code to the DAC

    When "Data Steward" fetches the list of access requests for "DS_A"
    Then there is one request for test dataset "DS_A" from "Dr. John Doe"
    When "Data Steward" sends a verification code to the DAC
    Then the response status code is "200"
    And the DAC receives an SMS with the verification code

    When "Data Steward" fetches the list of access requests for "DS_A"
    Then there is one request for test dataset "DS_A" from "Dr. John Doe"
    And the internal note of the request records the verification code

  Scenario: Granting access to the pending requests
    When "Data Steward" allows the pending requests from "Dr. John Doe"
    Then the user have access to the two test datasets

  Scenario: Confirming the status of access requests

    Given I am logged in as "Data Steward"
    And I am authenticated as "Data Steward"

    When "Data Steward" fetches the list of access requests for "all"
    Then the response status code is "200"

    And there is one request for test dataset "DS_A" from "Dr. John Doe"
    And the "status" of the request for dataset "DS_A" is "allowed"

    And there is one request for test dataset "DS_B" from "Dr. John Doe"
    And the "status" of the request for dataset "DS_B" is "allowed"

    And "Access Request Allowed" email was sent to "Central Data Steward"
    And the "ticket id" of the request for dataset "DS_B" is present in the email subject
    And "Access Request Accepted" email was sent to "Dr. John Doe"
    And set the state to "John Doe is allowed to download the test datasets"
