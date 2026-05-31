# Top-Level Architecture — Ignition Framework

```mermaid
%%{init: {'theme': 'base'}}%%
flowchart LR
 subgraph GlassBox["Layer I: GlassBox"]
        FE["GlassBox FE / AI generative UI"]
        BE["GlassBox BE / Management & Auth"]
  end
 subgraph Thinky["Layer II: Thinky"]
        Proxy["Routing Proxy"]
        Agent["Retreival Agents"]
  end
 subgraph DeepBackend["Layer III: DeepBackend"]
        AKB["AKB Instance"]
        IS["Inference Services"]
        DEX["Extractor Service"]
  end
 subgraph SubNet["Network Protected"]
        Thinky
        DeepBackend
  end
    FE <--> BE
    BE -- "1. Metadata/Admin/Stats" --> Proxy
    BE -- "2. Agentic Queries" --> Agent
    Proxy <--> AKB
    Agent <--> AKB & IS
    AKB <--> IS & DEX

    style FE fill:#E65100,stroke:#BF360C,color:#FFF3E0
    style BE fill:#1565C0,stroke:#0D47A1,color:#E3F2FD
    style Proxy fill:#00838F,stroke:#006064,color:#E0F7FA
    style Agent fill:#00695C,stroke:#004D40,color:#E0F2F1
    style AKB fill:#2E7D32,stroke:#1B5E20,color:#E8F5E9
    style IS fill:#4527A0,stroke:#311B92,color:#EDE7F6
    style DEX fill:#E65100,stroke:#BF360C,color:#FFF3E0
    style Thinky fill:#E0F7FA,stroke:#00838F,color:#004D40
    style DeepBackend fill:#E8F5E9,stroke:#2E7D32,color:#1B5E20
    style SubNet fill:#F3E5F5,stroke:#7B1FA2,stroke-dasharray:5 5,color:#4A148C
    style GlassBox fill:#E3F2FD,stroke:#1565C0,color:#0D47A1
```