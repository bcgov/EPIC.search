# EPIC Search — Project Guide

A plain-language guide to how EPIC Search works, what it is built from, and what
was learned while building it. Written for non-technical stakeholders who want to
understand the system, and for developers who are joining the project.

---

## Table of Contents

1. [What is EPIC Search?](#1-what-is-epic-search)
2. [System Architecture](#2-system-architecture)
3. [How a Search Works — Step by Step](#3-how-a-search-works--step-by-step)
4. [What is Vectorization?](#4-what-is-vectorization)
5. [What is pgvector?](#5-what-is-pgvector)
6. [What is Hybrid Parallel Search?](#6-what-is-hybrid-parallel-search)
7. [What is RAG?](#7-what-is-rag-retrieval-augmented-generation)
8. [Search Modes](#8-search-modes)
9. [Technology Stack](#9-technology-stack)
10. [Key Performance Learnings](#10-key-performance-learnings)
11. [Developer Reference — Key Files](#11-developer-reference--key-files)

---

## 1. What is EPIC Search?

EPIC Search is an AI-powered document search system built for the BC Government's
**Environmental Assessment Office (EAO)**. The EAO manages environmental assessments
for major projects in British Columbia — mines, pipelines, transmission lines, dams,
and more. Over the years these assessments have produced a vast library of reports,
schedules, applications, and correspondence.

EPIC Search lets EAO staff and stakeholders ask questions about these documents in
plain English, just like asking a colleague:

> "Get me Schedule B for the Woodfibre LNG project."

> "What are the Indigenous consultation records for the Coastal GasLink project?"

> "Show me the assessment of environmental effects for mines approved after 2018."

Instead of manually clicking through folders, the system understands the intent,
finds the most relevant document sections, and writes a concise AI-generated answer
with direct links to source documents.

### Scale

- Hundreds of individual EAO projects spanning decades
- Documents ranging from technical appendices to public comment submissions

---

## 2. System Architecture

### High-Level Picture

```
                          ┌─────────────────────────────────────────┐
                          │           User's Web Browser            │
                          │         (search-web · React)            │
                          └──────────────────┬──────────────────────┘
                                             │  HTTPS  (question + filters)
                                             │
                          ┌──────────────────▼──────────────────────┐
                          │            search-api                    │
                          │         (Python · Flask)                 │
                          │                                          │
                          │  • Relevance check                       │
                          │  • Project / document-type extraction    │
                          │  • Orchestrates the full pipeline        │
                          │  • Calls OpenAI for LLM tasks            │
                          └─────────┬──────────────────┬────────────┘
                                    │                  │
                     HTTP calls     │                  │  HTTPS
                     (internal)     │                  │
          ┌───────────────────────  │                  │
          │                         │                  │
          ▼                         │                  ▼
┌─────────────────────┐             │       ┌──────────────────┐
│   search-vector-api │◄────────────┘       │   Azure OpenAI   │
│  (Python · Flask)   │                     │                  │
│                     │                     │  • gpt-4.1-nano  │
│  • Hybrid search    │                     │    (summaries,   │
│  • Embedding gen.   │                     │     extraction)  │
│  • Re-ranking       │                     |                  |
│  • Result merging   │                     │                  │
└────────┬────────────┘                     └──────────────────┘
         │
         │  SQL + pgvector queries
         ▼
┌─────────────────────────────────────────────────────────────┐
│           Azure PostgreSQL Flexible Server                  │
│                                                             │
│   documents table          document_chunks table            │
│   ─────────────            ──────────────────               │
│   project_id               chunk_id                         │
│   document_name            document_id (FK)                 │
│   document_type            content (text)                   │
│   metadata (JSONB)         embedding (vector · 1536 dims)   │
│                            ts_vector (for keyword search)   │
│                                                             │
│             HNSW index · GIN index                          │
└─────────────────────────────────────────────────────────────┘
```

### Service Roles at a Glance

| Service | Language | Hosted on | Primary Responsibility |
|---|---|---|---|
| search-web | React + TypeScript | Azure App Service | User interface, result display |
| search-api | Python Flask | Azure App Service | Orchestration, LLM calls, parameter extraction |
| search-vector-api | Python Flask | Azure App Service | Vector search, keyword search, re-ranking |
| PostgreSQL + pgvector | SQL | Azure PostgreSQL Flexible Server | Storing document chunks and their embeddings |
| Azure OpenAI | — | Azure managed | LLM (gpt-4o) and embedding model (ada-002) |

### Network Topology

All three application services live inside an Azure Virtual Network, separated into
subnets and protected by Network Security Groups. Only the React frontend is reachable
from the internet; `search-api` and `search-vector-api` communicate over private
endpoints. The PostgreSQL database is never exposed outside the virtual network.

```
Internet
   │
   ▼
[ Frontend Subnet ]──── search-web (public HTTPS)
        │
        │ private endpoint
        ▼
[ API Subnet ] ───────── search-api
                │         search-vector-api
                │
                │ private endpoint
                ▼
[ Database Subnet ] ───── PostgreSQL (no public access)
```

---

## 3. How a Search Works — Step by Step

Here is what happens from the moment a user presses Enter to when they see the answer.
Times shown are approximate real-world measurements.

### Step 0 — Check the cache (~0ms if hit)

Before doing any work, `search-api` checks an in-memory response cache keyed on the
normalised query text with a 10-minute TTL. If an identical question was asked
recently, the cached answer is returned immediately. This is invisible to the user
but eliminates all LLM and database costs for repeated queries.

---

### Step 1 — Parallel Setup (~300–800ms, overlapped)

Four tasks start at the same time in separate threads:

1. **Relevance check** — Ask the LLM: "Is this question about EAO environmental
   assessments?" If the answer is no (e.g., the user typed "what is the weather
   today"), the system returns a polite out-of-scope message immediately without
   doing any search.

2. **Fetch project list** — Retrieve all known EAO projects (names + IDs) from the
   vector API so that the parameter extractor can match project names against them.

3. **Fetch document types** — Retrieve all document type categories (e.g.,
   "Schedule B", "Application", "Certificate") so they can be matched against
   the query.

4. **Fetch search strategies** — Retrieve the available search strategies
   (e.g., HYBRID_PARALLEL, semantic-only, keyword-only).

Running all four in parallel saves 2–4 seconds compared to doing them one after
another.

---

### Step 2 — Early Project Detection (~50ms, no LLM needed)

Before calling the LLM to understand the query, the system tries two fast short-cuts:

- **Name match** — Does the query text contain the name of a known project?
  For example, "woodfibre lng" matches the project "Woodfibre LNG Project" directly.

- **Metadata match** — Does the query describe a project's properties (type, region,
  proponent, status)? A scored matching system checks up to six dimensions. Projects
  are scored and ranked; the top match wins if it scores above the confidence
  threshold.

If a project is found this way, the LLM extraction step can be skipped or given a
strong hint, saving another 1–2 seconds.

---

### Step 3 — LLM Parameter Extraction (~1–2s)

If the project or other search parameters could not be determined from early
detection, the LLM is asked to read the query and fill in structured parameters:

```
Query: "get me schedule b for woodfibre lng project"

Extracted parameters:
  project_ids:          ["<woodfibre-lng-uuid>"]
  document_type_ids:    ["<schedule-b-uuid>"]
  search_strategy:      "HYBRID_PARALLEL"
  semantic_query:       "Schedule B environmental assessment woodfibre lng"
  location:             null
  years:                null
  project_status:       null
```

The extraction is done as a **single combined LLM call** rather than separate calls
for each parameter, which reduced the number of LLM round trips from four to one.

---

### Step 4 — Vector Search (~50–500ms)

`search-api` calls `search-vector-api` with the extracted parameters. The vector API:

1. Converts the `semantic_query` text into a 1536-dimension embedding vector using
   OpenAI ada-002.
2. Runs a **hybrid search** — semantic (vector) and keyword (BM25/full-text) at the
   same time.
3. Merges and re-ranks results using Reciprocal Rank Fusion (RRF).
4. Returns the top 15 most relevant document chunks.

The HNSW index on the embedding column means this query completes in roughly 1ms of
actual database time even against 3.6 million rows.

---

### Step 5 — Project Metadata Lookup (parallel with Step 4)

While the vector search is running, `search-api` fetches full project metadata (
description, proponent, current phase, decision date, legislation, etc.) from the
vector API. This enriches the AI summary prompt so the generated answer includes
accurate project context.

---

### Step 6 — AI Summary Generation (~1–2s)

The retrieved document chunks are assembled into a prompt and sent to the LLM
(gpt-4o). The LLM reads the actual document text and writes a clear, grounded answer
to the user's original question. Because the answer is based on real retrieved text
rather than the LLM's training data, it stays factual and cites the source documents.

---

### Step 7 — Response Returned to Browser

`search-api` assembles the final response:

- The AI-generated answer text
- A list of source documents with names, types, project, page numbers, and links
- Timing metrics for every pipeline stage (visible in the developer timing panel)
- Relevance scores for each result

The React frontend renders the answer text, groups documents by type, and shows
similarity scores. Users can click any document to view it or trigger a
"find similar" search.

---

### Full Timeline (typical query, no cache)

```
0ms ──────────────────────────────────────────────────────────── ~3000ms

[─────── Parallel Setup (relevance + 3 metadata fetches) ──────]  ~500ms
              [── Early detection ──]                              ~50ms
                        [── LLM extraction ──]                     ~1200ms
                                     [── Vector search ──]         ~200ms
                                     [── Metadata lookup ──]       ~200ms (overlapped)
                                                  [── Summary ──]  ~1000ms
                                                              [done]
```

---

## 4. What is Vectorization?

### The Short Version

Vectorization is the process of turning text into a list of numbers so that a
computer can measure how similar two pieces of text are — even when they use
completely different words to say the same thing.

### Analogy: GPS for Meaning

Think of GPS coordinates. Every location on Earth can be described with two numbers
(latitude and longitude). Paris is at (48.86, 2.35) and London is at (51.51, -0.13).
You can instantly calculate that these cities are close to each other because the
numbers are close to each other.

Vectorization does the same thing for *meaning*. Instead of two numbers, it uses
**1,536 numbers** (called a vector or embedding). Text about "environmental impact
assessment" and text about "assessment of environmental effects" will produce number
lists that are very close to each other, even though the exact words are different.
Text about "hockey scores" will produce a number list that is far away.

### How it Works in EPIC Search

1. When documents are first loaded into the system, every chunk of text (roughly a
   paragraph) is sent to OpenAI's embedding model.
2. Model returns a list of 1,536 floating-point numbers that represent the
   meaning of that text.
3. Those numbers are stored in the PostgreSQL database alongside the original text.

When a user searches:

1. The search query is also sent to same model, which returns its own 1,536 numbers.
2. The database compares the query's numbers against the numbers for every stored
   chunk, finding the chunks whose numbers are closest.
3. The closest chunks are the most semantically relevant results.

---

## 5. What is pgvector?

pgvector is an **extension to PostgreSQL** — the same popular relational database
used by millions of applications — that adds a new column type called `vector` and
the ability to search across vectors efficiently.

Without pgvector, finding the nearest neighbours among 3.6 million vectors would
require loading every row and computing 3.6 million cosine-similarity calculations,
which would take several minutes per query.

### HNSW Index

pgvector supports a special index type called **HNSW** (Hierarchical Navigable
Small World). HNSW builds a graph of vectors organised in layers, like a highway
system with express lanes — to find the nearest neighbours, the query starts on the
top (sparse) layer, rapidly narrows down a region, then descends to the bottom
(dense) layer for a final precise search.

In EPIC Search the HNSW index is configured with:

- `m = 32` — each node in the graph connects to 32 neighbours (higher = more
  accurate, more memory)
- `ef_construction = 400` — how thoroughly the graph is explored while being built
  (higher = better quality graph, slower to build)

Result: a nearest-neighbour query that would take minutes without an index completes
in **approximately 1ms** with the HNSW index, even against 3.6 million rows.

### Cosine Similarity

The similarity metric used is **cosine similarity**. Think of each vector as an
arrow pointing in 1,536-dimensional space. Cosine similarity measures the angle
between two arrows — a small angle (arrows pointing in the same direction) means
high similarity; a large angle means low similarity. This works better than raw
distance for text because the magnitude of the vector (how "loud" it is) matters
less than the direction (what it is talking about).

### GIN Index for Keyword Search

pgvector handles semantic search; keyword search uses a separate PostgreSQL index
type called **GIN** (Generalised Inverted Index) on a `tsvector` column. GIN
stores an inverted map from every word to the rows that contain it, enabling fast
full-text keyword lookups similar to a traditional search engine.

---

## 6. What is Hybrid Parallel Search?

EPIC Search uses a strategy called `HYBRID_PARALLEL` for most queries. It combines
two fundamentally different search methods and runs them simultaneously.

### Method 1 — Semantic Search (vector similarity)

- Converts the query to a vector with ada-002.
- Finds the chunks whose vectors are closest using the HNSW index.
- Good at: finding conceptually related content even if the exact words differ.
- Weakness: can miss results where exact terminology matters (e.g., a specific
  document number or legal clause).

### Method 2 — Keyword / BM25 Search

- Looks for documents that contain the actual words in the query.
- Uses the GIN index on the `tsvector` column.
- Good at: finding exact terms, acronyms, codes, and specific identifiers.
- Weakness: misses synonyms and paraphrases.

### Merging with Reciprocal Rank Fusion

Results from both methods are merged using **Reciprocal Rank Fusion (RRF)**. RRF
assigns every result a combined score based on its rank in each list (not its raw
score). A chunk that appears highly ranked in both lists scores very well; a chunk
that only appears in one list scores lower. This produces a merged ranking that is
consistently better than either method alone.

```
Semantic results          Keyword results
  1. chunk A                1. chunk B
  2. chunk B                2. chunk A
  3. chunk C                3. chunk D

After RRF merge:
  1. chunk B  (high in both lists)
  2. chunk A  (high in both lists)
  3. chunk C  (only semantic)
  4. chunk D  (only keyword)
```

---

## 7. What is RAG? (Retrieval Augmented Generation)

RAG stands for **Retrieval Augmented Generation**. It is the core strategy that
makes EPIC Search produce trustworthy answers instead of plausible-sounding
hallucinations.

### The Problem with Pure LLMs

A Large Language Model is trained on general internet text up to a
cutoff date. It knows nothing about the specific text of EAO assessment reports,
project decisions, or schedule documents. If you ask it "what does Schedule B of the
Woodfibre LNG assessment say about noise limits?" it will either confess it does not
know or, worse, invent a plausible-sounding but wrong answer.

### RAG Solves This

RAG splits the job into two stages:

**Stage 1 — Retrieve:** Search the actual document database to find the real,
relevant text chunks. These come from the real EAO documents.

**Stage 2 — Generate:** Give the retrieved text to the LLM and say: "Based *only*
on the following documents, answer this question." The LLM then writes a clear
summary grounded in the real source material.

```
User question
     │
     ▼
[Retrieve]  ──► PostgreSQL + pgvector ──► Top 15 relevant chunks (real text)
     │
     ▼
[Generate]  ──► LLM prompt:
                 "Here are the relevant document sections:
                  [chunk 1 text]
                  [chunk 2 text]
                  ...
                  Answer the user's question based only on these sections."
     │
     ▼
Grounded answer + source links
```

Because the answer is always derived from retrieved real documents, it stays
accurate. If the documents do not contain the answer, the system says so.

---

## 8. Search Modes

The system exposes two search modes selectable by the user or defaulted by the UI.

### Agent Mode (default)

The full pipeline described in Section 3. An LLM acts as an "agent" that:

- Plans the search strategy
- Extracts structured parameters from the natural language query
- Runs multi-step searches if one search is not enough
- Consolidates and de-duplicates results
- Generates a final summary

Agent mode is the most capable but does the most work. Most queries complete in
3–6 seconds.

### AI / RAG Mode

A simpler pipeline that skips some LLM reasoning steps:

- Still does relevance checking and parameter extraction
- Runs a single vector search
- Generates a summary with fewer context-building steps

AI mode is faster for straightforward queries but may be less accurate for complex
multi-step questions. It is a useful fallback if agent mode is slow.

---

## 9. Technology Stack

| Layer | Technology | Version / Notes |
|---|---|---|
| Frontend | React | With TypeScript |
| Frontend UI Library | Material UI (MUI) | BC Design Tokens theme |
| Frontend build | Vite | — |
| Frontend hosting | Azure App Service + NGINX | — |
| Orchestration API | Python Flask | `search-api` |
| Vector search API | Python Flask | `search-vector-api` |
| Database | PostgreSQL | Azure Flexible Server |
| Vector extension | pgvector | HNSW index |
| Embedding model | OpenAI text-embedding-ada-002 | 1,536 dimensions |
| LLM (summaries) | Azure OpenAI gpt-4.1-nano | `AZURE_OPENAI_DEPLOYMENT` env var |
| LLM (extraction) | Azure OpenAI (optionally gpt-4o-mini) | `AZURE_OPENAI_EXTRACTION_DEPLOYMENT` env var |
| Authentication | Keycloak OIDC | BC Gov identity provider |
| Hosting | Azure App Service | BC Gov Landing Zone |
| Secrets | Azure Key Vault (via env vars) | — |
| Cross-service comms | Plain HTTPS via `requests` + connection pool | HTTP adapter with pool_maxsize=10 |

---