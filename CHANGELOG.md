# Changelog

## Unreleased

Initial Django integration with local and explicit remote VAT, GST and EORI checks, migration-serializable validators, form fields, configurable synchronous and asynchronous clients, scoped testing fakes and an offline checkout example.

Registration validators distinguish simulated checks and require consistent identifiers, registry and cache evidence. Catch `RegistrationSimulated` before `RegistrationReviewRequired` to handle a test key separately. Explicit offline fakes still support both business branches. Fields honor Django error message overrides. Pass requester numbers at runtime to keep them out of model migrations.

No release is available on PyPI yet.
