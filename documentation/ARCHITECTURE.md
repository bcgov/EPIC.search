# Application Architecture

## Overview

EPIC Search is an AI-powered document search system for the BC Government's
Environmental Assessment Office (EAO). It combines vector + keyword ("hybrid")
search over PostgreSQL/pgvector with Azure OpenAI for query understanding and
answer generation (Retrieval-Augmented Generation).

## Components Diagram

```mermaid
graph TB
    Client["Client Browser"]
    WebUI["search-web<br/>React + TypeScript<br/>(Azure App Service + NGINX)"]
    WebAPI["search-api<br/>Python Flask Orchestrator<br/>(Azure App Service, private)"]
    VectorAPI["search-vector-api<br/>Python Flask Query Engine<br/>(Azure App Service, private)"]
    VectorDB[("PostgreSQL + pgvector<br/>Azure Flexible Server")]
    AOAI["Azure OpenAI<br/>gpt-4.1-nano (summaries/extraction)<br/>ada-002 (embeddings)"]
    Keycloak["Keycloak OIDC<br/>BC Gov Identity Provider"]
    Embedder["Document Embedder<br/>Python processor (VM, manual trigger)"]
    EpicApi["EPIC Public API"]
    Objstore[("BC Gov Object Storage (S3-compatible)<br/>nrs.objectstore.gov.bc.ca")]

    Client -->|HTTPS| WebUI
    WebUI -->|OIDC login/token| Keycloak
    WebUI -->|HTTPS + Bearer JWT| WebAPI
    WebAPI -->|HTTP, internal| VectorAPI
    VectorAPI -->|SQL + pgvector| VectorDB
    WebAPI -->|HTTPS, extraction + summarization| AOAI
    VectorAPI -->|HTTPS, embeddings| AOAI
    WebAPI -->|HTTPS, fetch doc for viewer| Objstore
    Embedder -->|Project/doc metadata| EpicApi
    Embedder -->|Download source docs| Objstore
    Embedder -->|Populates| VectorDB

    classDef app fill:#E3F2FD,stroke:#90CAF9,stroke-width:2px
    classDef data fill:#E0F2F1,stroke:#80CBC4,stroke-width:2px
    classDef external fill:#FFF3E0,stroke:#FFB74D,stroke-width:2px
    classDef auth fill:#F3E5F5,stroke:#CE93D8,stroke-width:2px

    class WebUI,WebAPI,VectorAPI,Embedder app
    class VectorDB data
    class AOAI,EpicApi,Objstore external
    class Keycloak auth
```

## Component Descriptions

- **search-web**: React/TypeScript front end. Handles the Keycloak OIDC login redirect, attaches the resulting JWT to every API call, and renders answers + source document lists.
- **search-api**: Flask orchestrator. Validates the JWT and role (`viewer`/`admin`), routes the query through `QueryRouter`, runs the agent pipeline (relevance check → parameter extraction → search → summarize), and serves the "view source document" proxy from object storage.
- **search-vector-api**: Flask query engine. Owns all database access — hybrid (semantic + keyword) search, result merging/re-ranking, and project/document-type metadata lookups. Not reachable from the internet; only `search-api` calls it.
- **PostgreSQL + pgvector**: Stores ~3.6M document chunks, their 1536-dim embeddings (HNSW index) and a `tsvector` column (GIN index) for keyword search. No public access — private endpoint only.
- **Azure OpenAI**: Tenant-scoped managed LLM service (gpt-4.1-nano for extraction/summarization, ada-002 for embeddings). Both `search-api` and `search-vector-api` call it directly over HTTPS; **no data is sent to the public OpenAI API** — only to the BC Gov tenant's Azure OpenAI resource.
- **Keycloak OIDC**: BC Gov's identity provider. Issues the JWT that `search-api` validates on every request via `flask-jwt-oidc`.
- **Document Embedder**: Offline/manually-triggered batch job. Pulls project + document metadata from the public EPIC API, downloads the referenced documents from BC Gov object storage, chunks/embeds/extracts keywords locally, writes to PostgreSQL, then deletes the local copy.

> An Ollama-based local LLM path exists in code (`LLM_PROVIDER=ollama`) as an alternative to Azure OpenAI, but the deployed environments run `LLM_PROVIDER=openai` → Azure OpenAI exclusively. Treat Ollama as dormant code, not a live data path, when reasoning about current risk.

## Query Routing (6 tiers, cheapest first)

`search-api`'s `QueryRouter` classifies every query before doing any expensive work, so trivial questions never reach the LLM or the vector database:

```mermaid
flowchart LR
    Q["Incoming query"] --> T0{"Tier 0<br/>Total project count?"}
    T0 -- yes --> R0["Answer from in-memory project list<br/>(no LLM, no vector search)"]
    T0 -- no --> T1{"Tier 1<br/>Typed count / name count /<br/>generic EAO question?"}
    T1 -- yes --> R1["Answer from project list / static text<br/>(no LLM, no vector search)"]
    T1 -- no --> T2{"Tier 2<br/>Metadata fact?<br/>(proponent, phase, status…)"}
    T2 -- yes --> R2["Answer from project metadata<br/>(no LLM, no vector search)"]
    T2 -- no --> T3{"Tier 3<br/>Comparison query?<br/>('compare X and Y')"}
    T3 -- yes --> R3["Per-project vector search in parallel<br/>+ comparison summarizer"]
    T3 -- no --> T4{"Tier 4<br/>Aggregation query?<br/>('summarize all mine EAs')"}
    T4 -- yes --> R4["Typed-candidate vector search<br/>+ aggregation summarizer"]
    T4 -- no --> T5["Tier 5<br/>Single-project document search<br/>(the default RAG path)"]
```

Tiers 0–2 never touch the LLM or the vector database — they are answered from an in-memory project list already cached by `search-api`. Tiers 3–5 are the only paths that reach Azure OpenAI and PostgreSQL.

## Application Flow — Tier 5 (default document search)

```mermaid
sequenceDiagram
    participant Client
    participant WebUI as search-web
    participant WebAPI as search-api
    participant VectorAPI as search-vector-api
    participant VectorDB as PostgreSQL/pgvector
    participant AOAI as Azure OpenAI

    Client->>WebUI: Submit query (logged in via Keycloak)
    WebUI->>WebAPI: HTTPS + Bearer JWT
    WebAPI->>WebAPI: Validate JWT + role (viewer/admin)
    WebAPI->>WebAPI: QueryRouter → Tier 5
    par Parallel setup
        WebAPI->>AOAI: Relevance check
        WebAPI->>VectorAPI: Fetch projects / doc types / strategies
    end
    WebAPI->>WebAPI: Early project detection (name/metadata match)
    opt Not resolved by early detection
        WebAPI->>AOAI: Combined parameter extraction (1 call)
    end
    WebAPI->>VectorAPI: Search request (resolved parameters)
    VectorAPI->>AOAI: Embed query (ada-002)
    VectorAPI->>VectorDB: Semantic search (HNSW) + keyword search (GIN) in parallel
    VectorDB-->>VectorAPI: Candidate chunks
    VectorAPI->>VectorAPI: Merge via Reciprocal Rank Fusion, re-rank
    VectorAPI-->>WebAPI: Top-N ranked chunks + metadata
    WebAPI->>AOAI: Generate grounded summary (gpt-4.1-nano)
    AOAI-->>WebAPI: Answer text
    WebAPI-->>WebUI: Answer + source document list + timings
    WebUI-->>Client: Render answer
```

## AI Models Configuration

| Purpose | Model | Provider |
|---------|-------|----------|
| Query understanding / extraction | `gpt-4.1-nano` | Azure OpenAI |
| Answer generation (RAG summary) | `gpt-4.1-nano` | Azure OpenAI |
| Embeddings | `text-embedding-ada-002` (1536 dims) | Azure OpenAI |
| Cross-encoder re-ranking | `cross-encoder/ms-marco-MiniLM-L-2-v2` | Self-hosted (search-vector-api) |

**Configuration**: `LLM_PROVIDER` selects `openai` (→ Azure OpenAI client) or `ollama` (self-hosted). Current deployments use `openai`. Azure OpenAI credentials (`AZURE_OPENAI_API_KEY`, `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_DEPLOYMENT`) are injected via environment variables sourced from Azure Key Vault.
