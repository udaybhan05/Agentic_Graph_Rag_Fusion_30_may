# Repo Connections — Local Integration Topology

End-to-end topology for the full local Ignition stack on the shared `ignition-net` Docker network.

```mermaid
graph TB
    subgraph hostBrowser["Host · Browser"]
        browser["User browser"]
    end

    subgraph ignitionNet["ignition-net · shared Docker network"]
        subgraph akbStack["AKB Stack · agentic-knowledge-base"]
            akb["akb :8000"]
            neo4j[(neo4j :7687)]
            weaviate[(weaviate :8080)]
            akbPg[(akb-postgres :5432)]
            akb --> neo4j
            akb --> weaviate
            akb --> akbPg
        end

        subgraph infraServices["Infrastructure Services"]
            inference["inference-service :8000"]
            docex["document-extractor :8000"]
        end

        subgraph agentStack["Agent Stack"]
            lra["retrieval-agent :8001"]
            lraPg[(lra-postgres :5432)]
            lra --> lraPg
        end

        proxy["thinky-proxy :8001"]

        subgraph gbStack["Glass Box Stack"]
            gbbe["glass-box-be :3000"]
            gbPg[(gb-postgres :5432)]
            gbRedis[(gb-redis :6379)]
            gbPdf["pdf-converter :3000"]
            gbbe --> gbPg
            gbbe --> gbRedis
            gbbe --> gbPdf
        end

        gbfe["glass-box-fe :80"]

        akb -->|embed / rerank| inference
        akb -->|extract docs| docex
        lra -->|search / retrieve| akb
        proxy -->|proxy to| akb
        gbbe -->|agent queries| lra
        gbbe -->|AKB proxy| proxy
    end

    browser -->|":3001"| gbfe
    browser -->|":3000 · API"| gbbe
    browser -->|":8001 · docs"| lra
    browser -->|":8000 · docs"| akb

    style hostBrowser fill:#faf5ff,stroke:#7c3aed,color:#4c1d95
    style ignitionNet fill:#eff6ff,stroke:#2563eb,color:#1e3a5f
    style akbStack fill:#ecfdf5,stroke:#059669,color:#064e3b
    style infraServices fill:#fff7ed,stroke:#c2410c,color:#7c2d12
    style agentStack fill:#fef3c7,stroke:#d97706,color:#78350f
    style gbStack fill:#fdf2f8,stroke:#be185d,color:#831843
```
