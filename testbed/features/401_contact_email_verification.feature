@download @ars
Feature: 401 Contact Email Verification
  As a user, I can verify another email address with a code sent to it,
  use it as contact email of an access request, and remove it again.

  Scenario: Starting contact email verification tests
    Given we have the state "John Doe is allowed to download the test datasets"
    And no contact email has been verified yet
    And no notification has been sent yet

  Scenario: Verifying a contact email with the code from the email

    Given I am logged in as "Dr. John Doe"
    And I am authenticated as "Dr. John Doe"

    When "Dr. John Doe" asks for a code for the contact email
    Then the response status code is "204"
    And "Contact Email Code" email was sent to the contact email

    When "Dr. John Doe" enters the code from the email
    Then the response status code is "201"
    And the contact email is listed as verified

  # ARS takes a second request for a dataset that John Doe can access already
  Scenario: Requesting access with the verified contact email

    When "Dr. John Doe" requests access to the test dataset "DS_A" with the contact email
    Then the response status code is "201"
    And "Access Request To DAC" email was sent to "Data Access Committee"
    And the email has the contact email in copy with its verification date

  Scenario: Removing the verified contact email

    When "Dr. John Doe" removes the contact email
    Then the response status code is "204"
    And no contact email is listed as verified

    When "Dr. John Doe" requests access to the test dataset "DS_B" with the contact email
    Then the response status code is "409"

  Scenario: The open request keeps the removed contact email

    Given I am logged in as "Data Steward"
    And I am authenticated as "Data Steward"

    When "Data Steward" fetches the list of access requests for "DS_A"
    Then there is one "pending" request for test dataset "DS_A" from "Dr. John Doe"
    And the request has the contact email with its verification date

    # A denied request leaves the grants and the pending requests as 400 set them
    When "Data Steward" denies the request
    Then the response status code is "204"
    And "Access Request Denied" email was sent to the contact email
    And no "Access Request Denied" email was sent
