---
status: proposed
date: 2026-12-21
tags: [security, backend]
---

# ADR-0053 — Connector verifies signed well-known values

## Summary

In the context of **the Connector taking the Crypt4GH public keys and API URLs it uses from the WKVS**

facing **anyone who controls that response, through a user-set URL, a TLS-intercepting proxy or a compromised ingress, choosing the key the Connector encrypts uploads to**

we decided for **a JWS of the values, signed offline with a dedicated Ed25519 key and checked by the Connector against two built-in public keys**

and neglected **HTTP Message Signatures, signing inside the WKVS, and a root key that signs the signing keys**

to achieve **values the Connector can trust without trusting the network or the cluster**

accepting that **ops re-sign on every change and every year, and that a leaked key or a withdrawn value needs a Connector release that users install**.

## Details

### Context

The Connector fetches `GET /values` from the WKVS on every run and uses the Crypt4GH public keys and API URLs in it.
TLS protects that request only when it reaches the real WKVS: a user can set `wkvs_api_url`, and a TLS-intercepting proxy or a compromised ingress can answer in its place.
The values change rarely.

### Decision

- **Signed offline.**
  Ops sign the values with an Ed25519 key that signs nothing else and stays out of the cluster, its deployment repository and CI.
  The WKVS gets the signed document as config.
- **A JWS in JSON serialization,** served at `GET /signed-values` as `application/jose+json`.
  Each protected header holds `alg: EdDSA`, `kid` (RFC 7638 thumbprint) and `typ: wkvs-values+jws`.
  The payload holds `iss: GHGA`, `iat`, `exp` one year later, and `values`, the object `GET /values` returns.
- **The WKVS checks its document at startup.**
  It doesn't start when the document fails to verify, has expired or differs from its config, and it warns 30 days before `exp`.
- **The Connector checks, in order,** that a signature's `kid` names a trusted key, or else asks the user to update; that this signature has `alg: EdDSA` and the `typ` above, and verifies; and that `iss` matches, `exp` hasn't passed and `iat` isn't in the future, allowing 60 seconds of skew.
  It then uses only the payload's `values`, and any failure stops the run.
- **Two keys built in.**
  Each Connector release trusts the current key and the next one.
  `wkvs_trusted_public_keys` replaces them for the demo and the test bed, with a warning on every run.
- **Rotation, once a year and on a suspected leak.**
  From releases that trust keys 1 and 2 and a document signed with key 1:
  1. Ops sign with key 2, which every verifying Connector trusts, so no user notices.
  2. The next release trusts keys 2 and 3.
  3. At the next rotation, ops sign with keys 3 and 2, so releases that trust keys 1 and 2 keep working.
  4. Once those releases are no longer supported, ops drop the key 2 signature, and their users are asked to update.
- `GET /values` stays unsigned, for the Data Portal and older Connectors.

### Consequences

- A fake WKVS, a proxy or an ingress can't change a value the Connector uses, but can still block the response.
- A missed re-signing stops every verifying Connector once the document expires.
- An attacker can replay an older document until it expires.
  So a value withdrawn for security, such as a leaked Crypt4GH key, takes the same steps as a leaked signing key: ops sign with the next key, and a Connector release stops trusting the old one.
- An installed Connector trusts a leaked key until its user updates.
- The sign and verify helpers live in ghga-service-commons, so the WKVS, the Connector and the demo chart share one format.

### Alternatives

- **HTTP Message Signatures (RFC 9421):** the signature sits in response headers, so it can't be kept or checked apart from one response, and it needs a library we don't use.
  jwcrypto, for JWS, is already in use.
- **Signing inside the WKVS:** the private key would sit in the cluster next to the config it protects.
- **A root key that signs the signing keys, as in The Update Framework:** it rotates keys without a Connector release, but adds a second key to guard, and a yearly rotation fits the release cycle.
