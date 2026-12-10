# Security Overview (for STRA Review)

This document collects the security-relevant facts a Security Threat and Risk
Assessment (STRA) typically needs: trust boundaries, authentication/authorization,
data classification, external dependencies, and known gaps. See
[ARCHITECTURE.md](ARCHITECTURE.md) for component detail,
[DATAFLOW.md](DATAFLOW.md) for the full data-flow diagrams, and
[INFRASTRUCTURE.md](INFRASTRUCTURE.md) for the Azure network layout.

## Authentication & Authorization

```mermaid
sequenceDiagram
    participant User as User Browser
    participant Keycloak as Keycloak OIDC
    participant WebUI as search-web
    participant WebAPI as search-api

    User->>WebUI: Visit app
    WebUI->>Keycloak: Redirect to login (OIDC Authorization Code flow)
    User->>Keycloak: Credentials
    Keycloak-->>WebUI: Authorization code → token exchange
    Keycloak-->>WebUI: JWT (contains sub, resource_access.roles)
    WebUI->>WebUI: Store token, silent-renew before expiry
    WebUI->>WebAPI: API request + Authorization: Bearer <JWT>
    WebAPI->>WebAPI: flask-jwt-oidc validates signature, issuer, audience, expiry
    alt Invalid / expired / missing token
        WebAPI-->>WebUI: 401 Unauthorized
    else Valid token, role not in [viewer, admin]
        WebAPI-->>WebUI: 403 Forbidden
    else Valid token + allowed role
        WebAPI->>WebAPI: Process request as that user
        WebAPI-->>WebUI: 200 + result
    end
```

- **Identity provider**: Keycloak OIDC (BC Gov-managed), Authorization Code flow with silent renewal (`search-web/public/silent-renew.html`).
- **Token validation**: every `search-api` route decorated with `@auth.require` or `@auth.requires_epic_search_role(...)` validates the JWT via `flask_jwt_oidc` before any handler code runs (`search-api/src/search_api/auth.py`).
- **Authorization model**: role-based, two roles — `viewer` and `admin` — read from the JWT's `resource_access.<audience>.roles` claim. There is currently no finer-grained (e.g., per-project) authorization; any authenticated `viewer` can search all indexed projects.
- **search-vector-api has no independent auth layer** — it trusts that only `search-api` can reach it, which is enforced entirely by network isolation (private endpoint, no public ingress). If that network boundary were ever misconfigured, `search-vector-api` would have no secondary control to fall back on. Treat the private-endpoint configuration as a **single point of failure for access control to the database layer**, not just a performance optimization.

## Data Classification

| Data | Classification | Notes |
|------|-----------------|-------|
| EAO project/document content | Public | Same documents published on the public EPIC website |
| Document embeddings | Public (derived) | Vector representation of public text; not reversible to exact original text, but closely tied to it |
| User query text | Low sensitivity | Could reveal what a user is researching; not stored beyond a 10-minute in-memory cache + application logs |
| JWT / user identity (`sub` claim) | Low sensitivity | BC Gov IDIR/identity subject; used transiently for RBAC and (if enabled) rate-limit keying — never persisted to the database |
| S3 / object storage credentials, Azure OpenAI API key, DB connection string | Secret | Stored in Azure Key Vault, injected as App Service application settings, never in source control |

**No private, personal, or restricted-classification EAO case data is deliberately ingested** — the embedder only pulls from the public EPIC document record.

## External Dependencies & Data Residency

| Dependency | Data sent | Residency / contractual boundary |
|------------|-----------|-----------------------------------|
| Azure OpenAI | Query text, retrieved document chunk text (all public content) | Stays inside the provisioned Azure OpenAI **tenant resource**; this is *not* the public openai.com API. Not used for model training per Microsoft's Azure OpenAI data-processing terms. |
| EPIC public API | None sent (read-only metadata pull) | Public BC Gov service |
| BC Gov Object Storage | Authenticated download/upload of document bytes | BC Gov-operated, S3-compatible |
| Keycloak OIDC | User credentials (browser ↔ Keycloak only; never touches `search-api`) | BC Gov-managed identity provider |

No data in this system crosses outside BC Gov / the provisioned Azure tenant boundary.

## Encryption

- **In transit**: HTTPS/TLS everywhere — browser↔search-web, search-web↔search-api, search-api↔search-vector-api, all↔Azure OpenAI, all↔PostgreSQL (private endpoints are still TLS-encrypted), embedder↔object storage.
- **At rest**: Azure PostgreSQL Flexible Server default encryption-at-rest; Azure Key Vault for secrets; App Service-managed storage for application code/config.

## Resilience / Availability Controls

- **Circuit breaker** on `search-api → search-vector-api` calls — fast-fails after repeated failures rather than queuing requests against a degraded dependency (`search-api/src/search_api/clients/vector_search_client.py`).
- **In-memory response cache** (10-minute TTL) reduces redundant load on the LLM and database for repeated identical queries.
- **Connection pooling** for inter-service HTTP calls.
