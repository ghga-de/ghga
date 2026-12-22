---
status: proposed
date: 2026-12-22
tags: [security, backend]
---

# ADR-0053 — Connector verifies signed well-known values

## Summary

In the context of **the Connector using the Crypt4GH public keys and API URLs it gets from the WKVS**

facing **the risk that a fake WKVS, a proxy or a compromised ingress hands the Connector a different Crypt4GH key and can then decrypt the uploads**

we decided for **the WKVS signing each response with an Ed25519 key, and the Connector checking the signature against a public key built into each release**

and neglected **an offline-signed JWS with expiry and key rotation, an HMAC, and HTTP Message Signatures**

to achieve **a Connector that only uses values the WKVS really sent, without extra work for ops**

accepting that **the private key lives in the cluster, old responses can be replayed until the key changes, and changing the key forces every Connector user to update**.

## Details

### Context

On every run, the Connector fetches `GET /values` from the WKVS and uses the Crypt4GH public keys and API URLs in the response.
TLS only helps if the request actually reaches our WKVS.
Users can point the Connector at another URL with `wkvs_api_url`, and a TLS-intercepting proxy or a compromised ingress can also answer in its place.
If any of them replaces the Crypt4GH public key, the Connector encrypts uploads for whoever holds the matching private key.

### Decision

We give the WKVS a dedicated Ed25519 private key, stored in a Kubernetes secret.
For every response of `GET /values` and `GET /values/{value_name}`, including `/values/storage_labels`, which the Data Portal reads, the WKVS signs the body bytes and sends the base64-encoded signature in a `WKVS-Signature` header.
It also sends a `WKVS-Key-ID` header with the hex SHA-256 hash of its raw public key.
The body itself stays the same.

The Connector verifies the signature against the raw body before parsing it, using the public key that ships with the release.
If the key ID doesn't match that key, the Connector stops and tells the user to update.
If a header is missing or the signature doesn't match, it stops and reports that the response can't be trusted.
For the demo and the test bed, the `wkvs_public_key` setting replaces the built-in key, and the Connector prints a warning on every run while it is set.

We don't support a smooth key rotation (for now).
To change the key, we release a Connector with the new public key and switch the WKVS to the new private key at the same time.
Older Connectors then stop working until their users update.

Both sides use the `cryptography` package, which the Connector already depends on and the WKVS will add.

### Consequences

- A fake WKVS, a proxy or an ingress can't change the values the Connector uses, but it can still block the response.
- Anyone who controls the WKVS pod or its config can get arbitrary values signed.
  We accept this because the cluster already holds the EKSS's Crypt4GH private key, so a cluster breach means bigger problems anyway.
- Old responses can be replayed until the key changes.
  If a value has to be withdrawn for security reasons, for example a leaked Crypt4GH key, we have to change the signing key as well.
- The key ID lets the Connector tell a key change from a tampered response, so it only asks users to update when that helps.
  The key ID isn't signed, so changing it only changes which error the user sees.
  It also leaves room for a Connector that trusts two keys, if we add key rotation later.
- The Data Portal and older Connectors ignore the new header.
  The Data Portal doesn't need to verify it, because anyone who can change its responses can also change its code.

### Alternatives

- An offline-signed JWS with an expiry date and two trusted keys would keep the private key out of the cluster and allow key changes without breaking Connectors.
  But ops would have to re-sign the values after every change and at least once a year, and a missed re-signing would stop every Connector.
- With an HMAC, the Connector would need the shared secret, and anyone can read the Connector's code.
- A signature inside the JSON body would require both sides to serialize the JSON identically.
- HTTP Message Signatures (RFC 9421) can also cover headers and other parts of the message, which we don't need, and would add a library we don't use yet.
