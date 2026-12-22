---
status: proposed
date: 2026-12-22
tags: [security, backend]
---

# ADR-0053 — Connector verifies signed well-known values

## Summary

In the context of **the Connector taking the Crypt4GH public keys and API URLs it uses from the WKVS**

facing **anyone who controls that response, through a user-set URL, a TLS-intercepting proxy or a compromised ingress, choosing the key the Connector encrypts uploads to**

we decided for **an Ed25519 signature that the WKVS puts in a header of every response, checked by the Connector against one built-in public key**

and neglected **an offline-signed JWS with expiry and key rotation, a keyed hash, and HTTP Message Signatures**

to achieve **values the Connector can trust without trusting the network, with no signing step for ops**

accepting that **the signing key sits in the cluster, an old response can be replayed until the key changes, and a key change forces every Connector user to update**.

## Details

### Context

The Connector fetches `GET /values` from the WKVS on every run and uses the Crypt4GH public keys and API URLs in it.
TLS protects that request only when it reaches the real WKVS: a user can set `wkvs_api_url`, and a TLS-intercepting proxy or a compromised ingress can answer in its place.
A changed Crypt4GH public key sends uploads to whoever holds the matching private key.

### Decision

- **The WKVS signs every response.**
  It holds an Ed25519 private key, from a Kubernetes secret, that signs nothing else.
  It signs the body bytes of `GET /values` and `GET /values/{value_name}` and sends the signature, base64-encoded, in the `WKVS-Signature` header.
  The body doesn't change.
- **The Connector verifies before it parses.**
  It checks the header against the body bytes with one public key built into each release.
  A missing header or a signature that doesn't verify stops the run and asks the user to update the Connector.
- **`wkvs_public_key` replaces the built-in key** for the demo and the test bed, and the Connector warns on every run when it is set.
- **A new key is a hard switch.**
  The WKVS changes keys when the Connector release with the new key goes out, and older Connectors stop until their users update.
- Both sides sign and verify with `cryptography`, which the Connector already uses and the WKVS adds.

### Consequences

- A fake WKVS, a proxy or an ingress can't change a value the Connector uses, but can still block the response.
- Whoever controls the WKVS pod or its config gets any values signed.
  The cluster already holds the EKSS's Crypt4GH private key, so this adds little to what a cluster breach exposes.
- An old response can be replayed until the key changes.
  So withdrawing a value for security, such as a leaked Crypt4GH key, takes a key change.
- With one key and no key ID, the Connector can't tell a key change from a changed response, so one error message covers both.
- The Data Portal and older Connectors ignore the header.
  The Data Portal doesn't verify, since whoever can change its responses can change its code too.

### Alternatives

- **A JWS signed offline, with `exp` and two trusted keys:** it keeps the key out of the cluster and changes keys without stopping Connectors.
  But ops re-sign on every change and every year, and a missed re-signing stops every Connector.
- **A keyed hash (HMAC):** the Connector would hold the secret, and anyone can read the Connector's code.
- **A signature inside the JSON body:** both sides would have to serialize the JSON byte for byte the same.
- **HTTP Message Signatures (RFC 9421):** they cover headers and more, and need a library we don't use; one header over the body is all the Connector needs.
