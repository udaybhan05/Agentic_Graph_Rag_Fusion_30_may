# Deep Architecture — Ignition Framework

```mermaid
%%{init: {'theme': 'base'}}%%
flowchart TB

%% ===== Layer I: User-Facing =====
subgraph FE["Frontend (SPA)"]
    FE_AI["AI Generative UI"]
    FE_Admin["Classical App Features"]
end

subgraph BE["Backend APIs"]
    BE_AI_Proxy["AI Streaming Proxy"]
    BEAPI["REST / WebSocket API"]
end

subgraph GlassBox["Layer I — User-Facing App"]
    FE
    BE
end

%% ===== Layer II: Gateway =====
subgraph Agent_Internal["Thinky Agent Core"]
    Intent["Intent Analysis"]
    Workflows["Agentic Workflows"]
    Strategy["Retrieval Strategy"]
    Persona["Persona-Based Response"]
end

subgraph Gateway["Layer II — Gateway (Thinky Agent)"]
direction TB
    Proxy["Routing Proxy / Metadata & Ingestion Config"]
    SharedConfig["Shared Configuration / Describes AKB Instances"]
    Agent_Internal
end

%% ===== Layer III: Backend =====
subgraph AKB_inner["AKB Components"]
    AKB_Admin["Administrative API"]
    AKB_Retrieval["Content Retrieval API"]
    AKB_Worker["Worker Service"]
end

subgraph DBs["Triple Data Store"]
direction LR
    RDB[("Relational DB")]
    VDB[("Vector DB")]
    GDB[("Graph DB")]
end

subgraph AKB["AKB Instance — Contracts"]
    AKB_inner
    DBs
end

subgraph DeepBackend["Layer III — Core Services"]
    AKB
    IS["Embeddings & Reranking Service / (Scalable)"]
    DEX["Data Extraction Service / (Scalable)"]
end

%% ===== Protected Infrastructure =====
subgraph Protected["Protected Infrastructure Access"]
    Gateway
    DeepBackend
end

%% ===== Connections =====
FE_AI --> BE_AI_Proxy
FE_Admin --> BEAPI
BEAPI --> Proxy
BE_AI_Proxy --> Agent_Internal
Proxy --> AKB_Admin & SharedConfig
Agent_Internal --> AKB_Retrieval & SharedConfig
AKB_Worker --> DBs
AKB_Retrieval --> DBs
AKB_Admin --> RDB
DEX --> AKB_Worker
IS --> AKB_Worker

%% ===== Node Styles =====
classDef feNode fill:#E65100,stroke:#BF360C,color:#FFF3E0,rx:6,ry:6
classDef beNode fill:#1565C0,stroke:#0D47A1,color:#E3F2FD,rx:6,ry:6
classDef agentNode fill:#00695C,stroke:#004D40,color:#E0F2F1,rx:6,ry:6
classDef proxyNode fill:#00838F,stroke:#006064,color:#E0F7FA,rx:6,ry:6
classDef akbNode fill:#2E7D32,stroke:#1B5E20,color:#E8F5E9,rx:6,ry:6
classDef dbNode fill:#4527A0,stroke:#311B92,color:#EDE7F6,rx:6,ry:6
classDef serviceNode fill:#AD1457,stroke:#880E4F,color:#FCE4EC,rx:6,ry:6

class FE_AI,FE_Admin feNode;
class BE_AI_Proxy,BEAPI beNode;
class Intent,Workflows,Strategy,Persona agentNode;
class Proxy,SharedConfig proxyNode;
class AKB_Admin,AKB_Retrieval,AKB_Worker akbNode;
class RDB,VDB,GDB dbNode;
class IS,DEX serviceNode;

%% ===== Container Styles =====
style GlassBox fill:#E3F2FD,stroke:#1565C0,stroke-width:2px,color:#0D47A1
style FE fill:#FFF3E0,stroke:#E65100,stroke-width:1.5px,color:#BF360C
style BE fill:#E3F2FD,stroke:#1565C0,stroke-width:1.5px,color:#0D47A1
style Gateway fill:#E0F7FA,stroke:#00838F,stroke-width:2px,color:#004D40
style Agent_Internal fill:#E0F2F1,stroke:#00695C,stroke-width:1.5px,color:#004D40
style DeepBackend fill:#E8F5E9,stroke:#2E7D32,stroke-width:2px,color:#1B5E20
style AKB fill:#C8E6C9,stroke:#388E3C,stroke-width:1.5px,color:#1B5E20
style AKB_inner fill:#E8F5E9,stroke:#43A047,stroke-width:1px,color:#2E7D32
style DBs fill:#EDE7F6,stroke:#5E35B1,stroke-width:1.5px,color:#311B92
style Protected fill:#F3E5F5,stroke:#7B1FA2,stroke-dasharray:5 5,stroke-width:2px,color:#4A148C
```