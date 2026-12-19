# Security policy

Report suspected vulnerabilities privately to [hello@avatcado.com](mailto:hello@avatcado.com). Include the Python, Django, SDK and package versions, impact and a minimal reproduction with dummy data. Keep vulnerability reports out of public issues until a fix is available.

Use supported Python and Django versions with current security patches. Keep keys on the server and revoke exposed credentials promptly. Do not store requester identifiers, API keys or signing secrets in migrations. Exclude sensitive settings, request bodies, raw traces, customer numbers, form values and HTTP headers from diagnostic reports.

Use Django's CSRF protections for browser forms. Apply authentication and rate limits to endpoints that opt into remote checks. Verify webhook signatures on the original raw request body before processing or parsing events.
