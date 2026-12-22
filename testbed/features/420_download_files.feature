@download @files
Feature: 34 Download files
  As a user, I can download files when I have a download token.

  Background:
    Given the download buckets are empty
    And I have an empty working directory for the GHGA connector
    And my Crypt4GH key pair has been stored in two key files

  Scenario: Downloading only vcf files in dataset A
    Given we have the state "download token for vcf files in dataset A"
    When I run the GHGA connector download command for "vcf" files in dataset "A"
    Then "vcf" files in dataset "A" have been downloaded

    When I run the decrypt command of the GHGA connector
    Then all downloaded files in dataset "A" have been properly decrypted

  Scenario: Downloading all files in dataset A
    Given we have the state "download token for all files in dataset A"
    When I run the GHGA connector download command for "all" files in dataset "A"
    Then "all" files in dataset "A" have been downloaded

    When I run the decrypt command of the GHGA connector
    Then all downloaded files in dataset "A" have been properly decrypted

  Scenario: Downloading all files in dataset B
    Given we have the state "download token for all files in dataset B"
    When I run the GHGA connector download command for "all" files in dataset "B"
    Then "all" files in dataset "B" have been downloaded

    When I run the decrypt command of the GHGA connector
    Then all downloaded files in dataset "B" have been properly decrypted

  Scenario: Refusing values signed with a key the connector doesn't trust
    Given the GHGA connector trusts another WKVS key
    When I run the GHGA connector download command with that key
    Then the command line message is "signs its values with a key this Connector doesn't know"

  Scenario: Finishing the download
    Then set the state to "files have been downloaded"
