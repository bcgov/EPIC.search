# Infrastructure & Deployment

## Azure Implementation

All EPIC Search resources live in resource group **`rg-epic-search`**, inside
the **EPIC.AI** billing subscriptions of the BC Gov Landing Zone
(`c4b0a8-dev`, `c4b0a8-test`, `c4b0a8-prod`, `c4b0a8-tools`). This resource
group is confirmed to be dedicated to EPIC Search — it does not share
infrastructure with other EAO/AOT systems in the same tenant.

### Network Architecture

```mermaid
graph TB
    WebUI["search-web<br/>(React/Vite + NGINX)<br/>Azure App Service"]
    WebAPI["search-api<br/>Private Endpoint<br/>Azure App Service"]
    VectorAPI["search-vector-api<br/>Private Endpoint<br/>Azure App Service"]
    VectorDB["vm-postgresql-vector<br/>Azure PostgreSQL Flexible Server<br/>(Standard_D8s_v3, General Purpose)<br/>Private Endpoint"]
    Embedder["vm-epic-search-embedder<br/>Azure VM<br/>Manual trigger"]
    AOAI["Azure OpenAI / Microsoft Foundry resource<br/>Private Endpoint"]

    FNSG["Frontend NSG"]
    ANSG["API NSG"]
    DNSG["Database NSG"]
    VNSG["VM NSG"]

    FNSG -.->|Secures| FSNET
    ANSG -.->|Secures| ASNET
    DNSG -.->|Secures| DSNET
    VNSG -.->|Secures| VSNET

    subgraph VNET["Azure Virtual Network — rg-epic-search"]
        subgraph FSNET["Frontend Subnet"]
            WebUI
        end
        subgraph ASNET["API Subnet"]
            WebAPI
            VectorAPI
        end
        subgraph DSNET["Database Subnet"]
            VectorDB
        end
        subgraph VSNET["VM Subnet"]
            Embedder
        end
    end

    WebUI -->|Private Endpoint| WebAPI
    WebAPI -->|Private Endpoint| VectorAPI
    VectorAPI -->|Private Endpoint| VectorDB
    WebAPI -->|Private Endpoint| AOAI
    VectorAPI -->|Private Endpoint| AOAI
    Embedder -->|Populates| VectorDB

    style VNET fill:none,stroke:#9E9E9E,stroke-width:2px
    style FSNET fill:none,stroke:#BDBDBD,stroke-width:1px,stroke-dasharray:5 5
    style ASNET fill:none,stroke:#BDBDBD,stroke-width:1px,stroke-dasharray:5 5
    style DSNET fill:none,stroke:#BDBDBD,stroke-width:1px,stroke-dasharray:5 5
    style VSNET fill:none,stroke:#BDBDBD,stroke-width:1px,stroke-dasharray:5 5
```

> **Naming gotcha**: `vm-postgresql-vector` is named like a VM but is a managed
> **PostgreSQL Flexible Server** (`Microsoft.DBforPostgreSQL/flexibleServers`) —
> a PaaS resource, not `Microsoft.Compute/virtualMachines`. Its storage
> ("the volume") is an internal property of the Flexible Server resource, not
> a separate disk you'll find in a VM/disk inventory. The only genuine VM in
> this resource group is the document embedder (`vm-epic-search-embedder`),
> which does have its own OS disk.

### Network Security Groups (NSGs)

| NSG | Purpose | Key Rules |
|-----|---------|-----------|
| Frontend NSG | Secures search-web | Allow HTTPS inbound from internet, allow health probe |
| API NSG | Protects search-api / search-vector-api | Allow traffic from Frontend/VM subnets only, block external access |
| Database NSG | Secures PostgreSQL | Allow API subnet only, block all external access |
| VM NSG | Controls embedder VM access | Allow maintenance/management access, allow outbound to EPIC API + object storage |

### Resource Inventory (by category)

| Category | Resources |
|----------|-----------|
| Compute | `search-web`, `search-api`, `search-vector-api` (Azure App Service); `vm-epic-search-embedder` (VM) |
| Database | `vm-postgresql-vector` (PostgreSQL Flexible Server + pgvector) |
| AI | Azure OpenAI / Microsoft Foundry resource (gpt-4o, ada-002) — currently scoped under the **Test** environment |
| Networking | VNet, Frontend/API/Database/VM subnets, NSGs per subnet, private endpoints for all internal service-to-service calls |
| Identity | Keycloak OIDC (BC Gov-managed, external to this resource group) |
| Secrets | Azure Key Vault (referenced by App Service application settings) |

## BC Gov Landing Zone Implementation

### Environment Structure

| Environment | Status | Description |
|-------------|--------|-------------|
| DEV | Planned | Development environment for building and testing new features |
| TEST | Deployed | Current deployment environment for testing and validation |
| PROD | Planned | Production environment for end-user access |
| TOOLS | Planned | Supporting tools and utilities for the application |

### Landing Zone Architecture

![BC Government Landing Zone Architecture](BCGovLandingZone.svg)

The application is built on the BC Government Landing Zone architecture,
which provides a standardized approach to deploying applications in Azure,
including mandatory hub/spoke networking, centrally-managed NSGs, and
Azure Policy guardrails.

See the [BC Gov Landing Zone documentation](https://developer.gov.bc.ca/docs/default/component/public-cloud-techdocs/azure/get-started-with-azure/bc-govs-azure-landing-zone-overview/).

## Security & Compliance

- All internal service-to-service traffic (`search-web → search-api`,
  `search-api → search-vector-api`, `→ PostgreSQL`, `→ Azure OpenAI`) uses
  Private Endpoints — nothing except `search-web` has a public ingress.
- Network isolation via subnet segregation, one NSG per subnet, least-privilege rules.
- User identity and role (`viewer`/`admin`) is established by Keycloak OIDC and
  enforced by `search-api` on every request — see [SECURITY.md](SECURITY.md) for
  the authentication/authorization flow and other STRA-relevant controls.
- Secrets (`AZURE_OPENAI_API_KEY`, `VECTOR_DB_URL`, S3 credentials, `SECRET_KEY`)
  are supplied as App Service application settings sourced from Azure Key Vault
  — never committed to source control.
- Compliance with BC Government cloud security standards (Landing Zone baseline).

## LLM Service

The system is coded to support two LLM providers, selected via `LLM_PROVIDER`:

| Provider | Status in this deployment | Notes |
|----------|---------------------------|-------|
| **Azure OpenAI** (`LLM_PROVIDER=openai`) | **Live** — the only provider actually configured in dev/test/prod | gpt-4o for extraction/summarization, ada-002 for embeddings. Private Endpoint; data stays within the Azure OpenAI tenant resource. |
| Ollama (`LLM_PROVIDER=ollama`) | Present in code, **not deployed** | Would require a self-hosted model-serving VM; no such VM exists in `rg-epic-search` today. Treat as dormant/unused for threat-modeling purposes unless a future deployment re-enables it. |

**Configuration**: `AZURE_OPENAI_API_KEY`, `AZURE_OPENAI_ENDPOINT`,
`AZURE_OPENAI_DEPLOYMENT` (and an optional separate
`AZURE_OPENAI_EXTRACTION_DEPLOYMENT` for a cheaper extraction model).

## Azure Implementation Architecture

### Detailed Component Diagram

```mermaid
graph TB
    Client["Client Browser"]
    WebUI["search-web<br/>React App, VITE/NGINX<br/>Azure App Service"]
    WebAPI["search-api<br/>Python Flask Orchestrator<br/>Private Endpoint Only<br/>Azure App Service"]
    VectorAPI["search-vector-api<br/>Python Flask Query Engine<br/>Private Endpoint<br/>Azure App Service"]
    VectorDB["vm-postgresql-vector<br/>Azure PostgreSQL Flexible Server<br/>Private Endpoint"]
    AOAI["Azure OpenAI<br/>gpt-4o + ada-002<br/>Private Endpoint"]
    Embedder["vm-epic-search-embedder<br/>Python Processor VM<br/>Manual Trigger"]

    FNSG["Frontend NSG"]
    ANSG["API NSG"]
    DNSG["Database NSG"]
    VNSG["VM NSG"]

    Client -->|HTTPS| WebUI
    WebUI -->|Private Endpoint| WebAPI
    WebAPI -->|Private Endpoint| VectorAPI
    VectorAPI -->|Private Endpoint| VectorDB
    WebAPI -->|Private Endpoint| AOAI
    VectorAPI -->|Private Endpoint| AOAI
    Embedder -->|Populates| VectorDB

    FNSG -.->|Secures| FSNET
    ANSG -.->|Secures| ASNET
    DNSG -.->|Secures| DSNET
    VNSG -.->|Secures| VSNET

    subgraph VNET["Azure Virtual Network"]
        subgraph FSNET["Frontend Subnet"]
            WebUI
        end
        subgraph ASNET["API Subnet"]
            WebAPI
            VectorAPI
        end
        subgraph DSNET["Database Subnet"]
            VectorDB
        end
        subgraph VSNET["VM Subnet"]
            Embedder
        end
    end

    style WebUI fill:#E3F2FD,color:#1565C0,stroke:#90CAF9,stroke-width:2px
    style WebAPI fill:#E3F2FD,color:#1565C0,stroke:#90CAF9,stroke-width:2px
    style VectorAPI fill:#E3F2FD,color:#1565C0,stroke:#90CAF9,stroke-width:2px
    style VectorDB fill:#E3F2FD,color:#1565C0,stroke:#90CAF9,stroke-width:2px
    style AOAI fill:#E3F2FD,color:#1565C0,stroke:#90CAF9,stroke-width:2px
    style Embedder fill:#E3F2FD,color:#1565C0,stroke:#90CAF9,stroke-width:2px
    style Client fill:#E8F5E9,color:#2E7D32,stroke:#81C784,stroke-width:2px
    style FNSG fill:#FFF3E0,color:#E65100,stroke:#FFB74D,stroke-width:2px
    style ANSG fill:#FFF3E0,color:#E65100,stroke:#FFB74D,stroke-width:2px
    style DNSG fill:#FFF3E0,color:#E65100,stroke:#FFB74D,stroke-width:2px
    style VNSG fill:#FFF3E0,color:#E65100,stroke:#FFB74D,stroke-width:2px
    style VNET fill:none,stroke:#9E9E9E,stroke-width:2px
    style FSNET fill:none,stroke:#BDBDBD,stroke-width:1px,stroke-dasharray:5 5
    style ASNET fill:none,stroke:#BDBDBD,stroke-width:1px,stroke-dasharray:5 5
    style DSNET fill:none,stroke:#BDBDBD,stroke-width:1px,stroke-dasharray:5 5
    style VSNET fill:none,stroke:#BDBDBD,stroke-width:1px,stroke-dasharray:5 5
```
