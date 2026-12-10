# EPIC.search Data Flow Documentation

## Data Source and Public Access

> **Note**: All documents indexed by EPIC Search originate from the public EAO
> record — the same documents are visible to anyone on the BC EPIC public
> website. Storage and transport of those documents is secured even though
> their content is not confidential.

- **BC EPIC public API** — the authoritative list of projects and documents.
- **BC Government Object Storage** (`nrs.objectstore.gov.bc.ca`, S3-compatible) — holds copies of the same publicly-available EPIC documents. Access to the *storage system* requires authenticated credentials even though the *documents* are public.
- No private, personal, or restricted-classification data is ingested by design — the pipeline only ever pulls from EAO's public document record.

## Trust Boundaries

This is the diagram most relevant to a STRA: it shows every point where data
crosses from one trust zone into another.

```mermaid
flowchart TB
    subgraph Internet["Public Internet (untrusted)"]
        User["EAO staff / public user<br/>(browser)"]
    end

    subgraph BCGov["BC Government network / identity"]
        Keycloak["Keycloak OIDC<br/>(authN)"]
        EpicApi["EPIC public API"]
        ObjStore[("BC Gov Object Storage<br/>authenticated S3-compatible")]
    end

    subgraph AzureVnet["Azure VNet — rg-epic-search (BC Gov Landing Zone, EPIC.AI subscription)"]
        subgraph FrontendSubnet["Frontend subnet (public ingress)"]
            WebUI["search-web<br/>App Service"]
        end
        subgraph ApiSubnet["API subnet (private endpoint only)"]
            WebAPI["search-api"]
            VectorAPI["search-vector-api"]
        end
        subgraph DbSubnet["DB subnet (private endpoint only)"]
            VectorDB[("PostgreSQL + pgvector<br/>vm-postgresql-vector<br/>Flexible Server")]
        end
        subgraph VmSubnet["VM subnet"]
            Embedder["Document Embedder VM"]
        end
    end

    subgraph MSFT["Microsoft tenant-bound service (logically external, contractually in-tenant)"]
        AOAI["Azure OpenAI<br/>(gpt-4o, ada-002)"]
    end

    User -->|"1 · HTTPS, credentials"| Keycloak
    User -->|"2 · HTTPS + JWT"| WebUI
    WebUI -->|"3 · HTTPS + JWT"| WebAPI
    WebAPI <-->|"4 · internal HTTP"| VectorAPI
    VectorAPI -->|"5 · SQL (private endpoint)"| VectorDB
    WebAPI -->|"6 · HTTPS, query text + retrieved chunk text"| AOAI
    VectorAPI -->|"6 · HTTPS, query text"| AOAI
    WebAPI -->|"7 · HTTPS, authenticated, proxies document bytes to user"| ObjStore
    Embedder -->|"8 · HTTPS, project/doc metadata"| EpicApi
    Embedder -->|"9 · HTTPS, authenticated, downloads source docs"| ObjStore
    Embedder -->|"10 · SQL (private endpoint)"| VectorDB

    classDef untrusted fill:#FFEBEE,stroke:#EF9A9A,stroke-width:2px
    classDef bcgov fill:#E8F5E9,stroke:#81C784,stroke-width:2px
    classDef azure fill:#E3F2FD,stroke:#90CAF9,stroke-width:2px
    classDef data fill:#E0F2F1,stroke:#80CBC4,stroke-width:2px
    classDef msft fill:#FFF3E0,stroke:#FFB74D,stroke-width:2px

    class User untrusted
    class Keycloak,EpicApi,ObjStore bcgov
    class WebUI,WebAPI,VectorAPI,Embedder azure
    class VectorDB data
    class AOAI msft
```

**Boundary-crossing points to call out in a STRA:**

| # | Crossing | What crosses it | Control |
|---|----------|------------------|---------|
| 1–2 | Internet → BC Gov / Azure | User credentials (to Keycloak only), then a bearer JWT | TLS 1.2+, OIDC, JWT signature + audience/role validation on every `search-api` request |
| 3 | Frontend subnet → API subnet | JWT + query text | Private network path; `search-api` re-validates the JWT (search-web never trusts its own token blindly) |
| 4 | API subnet internal | Resolved search parameters, result chunks | Internal HTTP, no public exposure — `search-vector-api` has no public ingress |
| 5, 10 | API/VM subnet → DB subnet | SQL queries, document chunk text, embeddings | Private endpoint; PostgreSQL has no public IP |
| 6 | Azure VNet → Azure OpenAI | Query text and retrieved *public* document text, sent for embedding/summarization | Stays inside the Microsoft/Azure OpenAI tenant boundary — **not** the public openai.com API; no training on submitted data under the Azure OpenAI data-processing terms |
| 7, 9 | Azure VNet ↔ BC Gov Object Storage | Document bytes (public EAO documents) | TLS + authenticated S3-compatible credentials; credentials never exposed to the browser — `search-api` proxies the bytes |
| 8 | VM subnet → EPIC public API | Project/document metadata (public) | TLS; no credentials required (public API) |

## System Data Flow Overview

```mermaid
flowchart TB
    subgraph Ingestion["Data Ingestion (offline, manually triggered)"]
        EPIC["EPIC Public API"]
        S3[("BC Gov Object Storage")]
        Embedder["Document Embedder"]
    end

    subgraph Store["Storage"]
        VectorDB[("PostgreSQL / pgvector")]
    end

    subgraph Query["Query Processing (online, per request)"]
        UI["search-web"]
        WebAPI["search-api"]
        VectorAPI["search-vector-api"]
        AOAI["Azure OpenAI"]
    end

    EPIC -->|Project & document metadata| Embedder
    S3 -->|Authenticated download| Embedder
    Embedder -->|Chunks, embeddings, keywords, metadata| VectorDB

    UI -->|User query + JWT| WebAPI
    WebAPI -->|Resolved parameters| VectorAPI
    VectorAPI -->|SQL query| VectorDB
    VectorDB -->|Candidate chunks| VectorAPI
    VectorAPI -->|Ranked chunks| WebAPI
    WebAPI -->|Query / chunk text| AOAI
    AOAI -->|Extracted params / generated answer| WebAPI
    WebAPI -->|Answer + sources| UI
    WebAPI -.->|On "view document" click only| S3

    classDef public fill:#E3F2FD,stroke:#90CAF9,stroke-width:2px
    classDef secure fill:#E8F5E9,stroke:#81C784,stroke-width:2px
    classDef process fill:#F3E5F5,stroke:#CE93D8,stroke-width:2px
    classDef query fill:#FFF3E0,stroke:#FFB74D,stroke-width:2px

    class EPIC public
    class S3 secure
    class Embedder,VectorDB process
    class UI,WebAPI,VectorAPI,AOAI query
```

## Document Processing (Ingestion) Flow

```mermaid
sequenceDiagram
    participant EPIC as EPIC API
    participant S3 as BC Gov Object Storage
    participant Embedder as Document Embedder
    participant VectorDB as PostgreSQL/pgvector

    Note over EPIC,VectorDB: Manually-triggered batch job

    Embedder->>EPIC: Query project list
    EPIC-->>Embedder: Project metadata
    loop For each project
        Embedder->>EPIC: Get document links
        EPIC-->>Embedder: Document metadata
        loop For each document
            Embedder->>S3: Authenticated download
            S3-->>Embedder: Document bytes
            Note over Embedder: Chunk → embed (ada-002) →<br/>extract keywords → build tsvector
            Embedder->>VectorDB: Store chunks, embeddings, metadata
            Note over Embedder: Delete local copy
        end
    end
```

## User Query Flow (Tier 5 — document search)

```mermaid
sequenceDiagram
    participant User as User Browser
    participant UI as search-web
    participant WebAPI as search-api
    participant VectorAPI as search-vector-api
    participant VectorDB as PostgreSQL/pgvector
    participant AOAI as Azure OpenAI

    User->>UI: Submit search query (JWT from Keycloak)
    UI->>WebAPI: Forward query + JWT
    WebAPI->>WebAPI: Validate JWT, role check
    WebAPI->>VectorAPI: Search request
    VectorAPI->>AOAI: Embed query text
    par Hybrid search
        VectorAPI->>VectorDB: Semantic search (HNSW)
        VectorAPI->>VectorDB: Keyword search (GIN / tsvector)
    end
    VectorDB-->>VectorAPI: Candidate chunks
    VectorAPI->>VectorAPI: Merge (Reciprocal Rank Fusion) + re-rank
    VectorAPI-->>WebAPI: Ranked chunks + metadata
    WebAPI->>AOAI: Generate grounded summary
    AOAI-->>WebAPI: Answer text
    WebAPI-->>UI: Answer + sources + timings
    UI-->>User: Display results
    opt User clicks "view source document"
        User->>WebAPI: Request document by reference
        WebAPI->>S3: Authenticated fetch
        S3-->>WebAPI: Document bytes
        WebAPI-->>User: Stream document
    end
```

## Data Flow Stages

### 1. Data Ingestion (Document Embedder)

| Stage | Process | Details |
|-------|---------|----------|
| Discovery | EPIC API query | Project listings + document metadata |
| Retrieval | Authenticated download | Documents pulled from BC Gov object storage, publicly viewable content |
| Processing | Local processing | Chunking, ada-002 embedding, keyword extraction (local to the embedder VM) |
| Storage | PostgreSQL/pgvector | Chunks, embeddings, `tsvector`, metadata |
| Cleanup | Local cleanup | Temporary document copies deleted after processing |

### 2. Query Flow (User Interaction)

| Stage | Component | Process |
|-------|-----------|---------|
| Auth | Keycloak | OIDC login, issues JWT with `viewer`/`admin` role claim |
| Query submission | search-web | User query + JWT sent over HTTPS |
| Orchestration | search-api | JWT/role validation, query routing, agent pipeline |
| Vector search | search-vector-api | Hybrid semantic + keyword search, RRF merge, re-ranking |
| Database | PostgreSQL/pgvector | Retrieves relevant chunks via private endpoint |
| Generation | Azure OpenAI | Query extraction and grounded answer generation |
| Document view (optional) | search-api → object storage | Proxies original document bytes to the user on demand |

## Component Data Interactions

| Source | Target | Data | Notes |
|--------|--------|------|-------|
| EPIC Public API | Embedder | Project & document metadata | Public |
| BC Gov Object Storage | Embedder | Raw document bytes | Public content, authenticated transport |
| Embedder | PostgreSQL | Embeddings, chunk text, metadata | — |
| search-web | search-api | User query, JWT | Bearer token per request |
| search-api | search-vector-api | Resolved search parameters | Internal network only |
| search-vector-api | PostgreSQL | SQL/pgvector queries | Private endpoint only |
| search-api / search-vector-api | Azure OpenAI | Query text, retrieved chunk text | Stays within Azure OpenAI tenant boundary |
| search-api | BC Gov Object Storage | Document key (on-demand viewer) | Credentials held server-side only |
| search-api | search-web | Answer, source list, timings | — |

## Data Retention and Privacy

- All processed document content originates from the public EAO record — no private/restricted data is deliberately ingested.
- The query text a user types is **not** stored persistently; it exists only in the in-memory 10-minute response cache (keyed by normalized text) and in application logs.
- The JWT's `sub` claim (user identity) is used transiently for rate-limit keying and RBAC — see [SECURITY.md](SECURITY.md) for how that identity data is handled.
- Vector database contents: document embeddings, chunk text, and public metadata/source references only.
- Azure OpenAI is used under Microsoft's Azure OpenAI data-processing terms (prompts/completions are not used to train Microsoft's models and do not leave the provisioned tenant resource).

## Performance Considerations

| Stage | Consideration | Mitigation |
|-------|--------------|------------|
| Document processing | Large downloads | Temporary storage, immediate cleanup |
| Vector search | Query performance at 3.6M+ rows | HNSW index (~1ms) + GIN index for keyword search |
| LLM calls | Round-trip latency | Combined parameter-extraction call, parallelized setup calls |
| Result delivery | Response size | Top-N chunk limiting |

> The embedding/ingestion pipeline is manually triggered by design, allowing controlled updates and maintenance windows.
