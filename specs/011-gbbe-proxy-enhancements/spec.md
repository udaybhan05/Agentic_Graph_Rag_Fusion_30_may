# Spec 011: Glass-Box-BE Proxy Enhancements — Glass Box Redesign

**Created:** 2026-04-13
**Last Updated:** 2026-04-14
**Status:** DONE — All tasks implemented and tested
**Repo:** `glass-box-be`
**Requested by:** Tetiana (FE), documented in `agent-redesign-implementation.md`
**Priority:** MEDIUM — C1 blocks FE chat rename UX

---

## Table of Contents

1. [Overview](#1-overview)
2. [C1: Chat Rename with isCustomTitle](#2-c1-chat-rename-with-iscustomtitle)
3. [C2: Conversation Favorites](#3-c2-conversation-favorites)
4. [C3: User Preferences Endpoint](#4-c3-user-preferences-endpoint)
5. [New Proxy Routes for LRA Endpoints](#5-new-proxy-routes-for-lra-endpoints)
6. [Dependency Graph](#6-dependency-graph)
7. [File Map](#7-file-map)

---

## 1. Overview

This spec covers changes to the **Glass-Box-BE** NestJS backend. These are "owned entity"
changes — GBBE owns the conversation and user entities, unlike LRA endpoints (Specs 009/010)
which GBBE merely proxies.

Additionally, Section 5 lists new proxy routes GBBE needs for the new LRA endpoints defined
in Spec 009.

### Priority Order

| # | Task | Effort | Blocks FE | Repo | Status |
|---|------|--------|-----------|------|--------|
| C1 | Chat rename (isCustomTitle) | 4-6 hrs | Yes — rename UX | glass-box-be | **DONE** |
| C2 | Conversation favorites | 2-4 hrs | No — favorites filter | glass-box-be | **DONE** |
| C3 | User preferences | 4-8 hrs | No — settings page | glass-box-be | **DONE** |
| — | New proxy routes | 2-4 hrs | Yes — for A2, A4-A7 | glass-box-be | **DONE** |

### Architecture Context

GBBE sits between the FE and LRA. It owns some entities (users, conversations) in its own
PostgreSQL database, and proxies other requests to LRA:

```
Glass-Box-FE (React)
    |
    v
Glass-Box-BE (NestJS, port 3000)
    ├── Own entities: User, AgentConversation, Notification, AuditLog
    ├── Own logic: Auth (JWT), RBAC, WebSocket
    └── Proxy to LRA: /api/agent → /copilot, /api/agent/tools → /api/glass-box/tools
        |
        v
    LRA (FastAPI, port 8005)
        ├── Agent graph execution
        ├── Conversation metadata (checkpointer)
        └── Tools, feedback, export, etc.
```

---

## 2. C1: Chat Rename with isCustomTitle — DONE

**Priority:** MEDIUM — blocks FE chat rename UX
**Effort:** 4-6 hours

### 2.1 Problem Statement

Currently, `ConversationMiddleware.finalizeResponse()` auto-generates a title for every
conversation by taking the first 100 characters of the agent's response. This happens on
**every turn**, meaning any manual rename by the user is immediately overwritten on the next
agent response.

### 2.2 Current State

**Entity:** `AgentConversation`
File: `glass-box-be/src/features/agent-integration/entities/agent-conversation.entity.ts`

```typescript
@Entity('agent_conversations')
export class AgentConversation {
    @PrimaryColumn('uuid')
    id: string;

    @Column()
    userId: string;

    @Column({ type: 'varchar', length: 1024 })
    title: string;

    @Column({ nullable: true })
    templateId: string;

    @Column({ type: 'jsonb', nullable: true })
    config: Record<string, any>;

    @CreateDateColumn()
    createdAt: Date;

    @Column({ type: 'timestamptz' })
    lastActivityAt: Date;
}
```

**No `isCustomTitle` column exists.**

**Auto-titling logic:**
File: `glass-box-be/src/features/agent-integration/services/conversation-middleware.service.ts`
Lines 79-111 (`finalizeResponse` method):

```typescript
async finalizeResponse(conversationId: string, agentResponse: string): Promise<void> {
    const conversation = await this.conversationService.findById(conversationId);
    if (!conversation) return;

    // Auto-generate title from first 100 chars of response
    const title = agentResponse.substring(0, 100).trim();
    if (title) {
        conversation.title = title;
    }

    conversation.lastActivityAt = new Date();
    await this.conversationService.save(conversation);
}
```

**Manual rename endpoint:**
There is a `PUT /api/conversations/:id/title` endpoint in `ConversationController` that
updates the title. But after the next agent response, `finalizeResponse` overwrites it.

### 2.3 Required Changes

**Step 1: Add column to entity**

```typescript
@Entity('agent_conversations')
export class AgentConversation {
    // ... existing columns ...

    @Column({ type: 'boolean', default: false })
    isCustomTitle: boolean;
}
```

**Step 2: Create migration**

```bash
pnpm typeorm migration:generate src/shared-kernel/database/migrations/AddIsCustomTitle
```

Migration SQL:

```sql
ALTER TABLE agent_conversations ADD COLUMN "isCustomTitle" boolean NOT NULL DEFAULT false;
```

**Step 3: Guard in finalizeResponse**

File: `conversation-middleware.service.ts`

```typescript
async finalizeResponse(conversationId: string, agentResponse: string): Promise<void> {
    const conversation = await this.conversationService.findById(conversationId);
    if (!conversation) return;

    // Skip auto-titling if user manually renamed this conversation
    if (!conversation.isCustomTitle) {
        const title = agentResponse.substring(0, 100).trim();
        if (title) {
            conversation.title = title;
        }
    }

    conversation.lastActivityAt = new Date();
    await this.conversationService.save(conversation);
}
```

**Step 4: Set flag on manual rename**

In `ConversationService.updateConversationTitle()`:

```typescript
async updateConversationTitle(id: string, title: string): Promise<AgentConversation> {
    const conversation = await this.findById(id);
    conversation.title = title;
    conversation.isCustomTitle = true;  // NEW: mark as custom
    return this.repository.save(conversation);
}
```

**Step 5: Include in list response DTO**

If the list conversations response DTO doesn't already include `isCustomTitle`, add it so
the FE knows which conversations have custom titles:

```typescript
export class ConversationListItemDto {
    id: string;
    title: string;
    isCustomTitle: boolean;  // NEW
    templateId: string;
    createdAt: Date;
    lastActivityAt: Date;
}
```

### 2.4 Edge Cases

**Q: User renames a conversation, then wants to go back to auto-titling?**
A: Either provide a "Reset title" action in the FE that sets `isCustomTitle = false` and
triggers a re-title, or just let the user manually clear the title. For MVP, not needed.

**Q: First turn always auto-titles even if isCustomTitle is false?**
A: Yes, that's the intended behavior. `isCustomTitle` only becomes `true` when the user
manually renames.

### 2.5 Testing — DONE

Unit tests in `conversation-middleware.service.spec.ts` (6 tests):
- `finalizeResponse` auto-titles when `isCustomTitle` is false
- `finalizeResponse` skips auto-titling when `isCustomTitle` is true
- `finalizeResponse` still updates `lastActivityAt` when `isCustomTitle` is true
- Handles missing conversation (ForbiddenException swallowed)
- Skips when content is empty/whitespace
- Truncates title to 100 chars

Unit tests in `conversation.service.spec.ts` (4 tests for C1):
- `updateConversationTitle` sets `isCustomTitle = true`
- Truncates to 100 chars
- Throws NotFoundException when not found
- Throws ForbiddenException when user mismatch

---

## 3. C2: Conversation Favorites — DONE

**Priority:** LOW — enriches FE sidebar with favorites filter
**Effort:** 2-4 hours

### 3.1 Current State

- No `isFavorite` field on `AgentConversation` entity
- No toggle endpoint
- FE sidebar has no favorites filter or pin functionality

### 3.2 Required Changes

**Step 1: Add column to entity**

```typescript
@Column({ type: 'boolean', default: false })
isFavorite: boolean;
```

**Step 2: Create migration**

```sql
ALTER TABLE agent_conversations ADD COLUMN "isFavorite" boolean NOT NULL DEFAULT false;
CREATE INDEX idx_agent_conversations_favorite
    ON agent_conversations ("userId", "isFavorite")
    WHERE "isFavorite" = true;
```

The partial index ensures fast lookups of favorited conversations per user.

**Step 3: Add toggle endpoint**

File: `glass-box-be/src/features/agent-integration/controllers/agent-conversation.controller.ts`

```typescript
@Put(':id/favorite')
async toggleFavorite(
    @Param('id') id: string,
    @Req() req: AuthenticatedRequest,
): Promise<AgentConversation> {
    return this.conversationService.toggleFavorite(id, req.user.id);
}
```

Service:

```typescript
async toggleFavorite(id: string, userId: string): Promise<AgentConversation> {
    const conversation = await this.findByIdAndUser(id, userId);
    conversation.isFavorite = !conversation.isFavorite;
    return this.repository.save(conversation);
}
```

**Step 4: Include in list response**

Add `isFavorite` to the conversation list DTO and optionally add a `favorite` query
parameter to filter:

```typescript
@Get()
async listConversations(
    @Query('userId') userId: string,
    @Query('favorite') favorite?: boolean,  // NEW: optional filter
): Promise<ConversationListItemDto[]> {
    // ...
}
```

### 3.3 Testing — DONE

Unit tests in `conversation.service.spec.ts` (6 tests for C2):
- `toggleFavorite` flips false → true
- `toggleFavorite` flips true → false
- Throws NotFoundException when not found
- Throws ForbiddenException when user mismatch
- `mapToDto` includes `isFavorite` in DTO
- `mapToDto` defaults `isFavorite` to false when undefined

Controller endpoint `PUT /conversations/:id/favorite` added with:
- `favorite` query param on `GET /conversations` for list filtering
- Query builder path applies `isFavorite` filter when provided

---

## 4. C3: User Preferences Endpoint — DONE

**Priority:** LOW — enables FE Settings page
**Effort:** 4-8 hours

### 4.1 Current State

**User entity:**
File: `glass-box-be/src/features/user-management/entities/user.entity.ts`

```typescript
@Entity('users')
export class User {
    @PrimaryGeneratedColumn('uuid')
    id: string;

    @Column({ unique: true })
    email: string;

    @Column()
    displayName: string;

    @Column({ nullable: true })
    avatarUrl: string;

    @Column('simple-array')
    roles: string[];

    @CreateDateColumn()
    createdAt: Date;

    @UpdateDateColumn()
    updatedAt: Date;
}
```

No preferences entity, no preferences endpoint, no preferences of any kind.

### 4.2 Design Decision: Separate Entity vs. JSONB Column

**Option A: JSONB column on User (RECOMMENDED for MVP)**

Pros: No new table, no join, simple migration
Cons: Schema changes require migration, hard to query individual prefs

```typescript
@Column({ type: 'jsonb', default: {} })
preferences: UserPreferences;
```

**Option B: Separate UserPreference entity**

Pros: Clean separation, can version independently, easier to extend
Cons: Extra table, extra join, more code

**Recommendation:** Start with **Option A** (JSONB column). If preferences grow complex
(100+ keys, per-key versioning needed), extract to a separate entity later.

### 4.3 Preferences Schema

```typescript
interface UserPreferences {
    theme?: 'light' | 'dark' | 'system';
    defaultPersonaId?: string;
    defaultPersonaName?: string;
    notifications?: {
        email: boolean;
        inApp: boolean;
    };
    sidebar?: {
        defaultTab: 'all' | 'favorites' | 'recent';
        sortOrder: 'recent' | 'alphabetical';
    };
    export?: {
        defaultFormat: 'json' | 'csv' | 'txt';
    };
}
```

### 4.4 Implementation Steps

**Step 1: Add column to User entity**

```typescript
@Column({ type: 'jsonb', default: {} })
preferences: Record<string, any>;
```

**Step 2: Create migration**

```sql
ALTER TABLE users ADD COLUMN preferences jsonb NOT NULL DEFAULT '{}';
```

**Step 3: Add endpoints**

File: `glass-box-be/src/features/user-management/controllers/user.controller.ts`

```typescript
@Get('preferences')
async getPreferences(@Req() req: AuthenticatedRequest): Promise<UserPreferences> {
    const user = await this.userService.findById(req.user.id);
    return user.preferences;
}

@Put('preferences')
async updatePreferences(
    @Req() req: AuthenticatedRequest,
    @Body() preferences: UpdatePreferencesDto,
): Promise<UserPreferences> {
    return this.userService.updatePreferences(req.user.id, preferences);
}
```

**Step 4: Create DTO**

```typescript
export class UpdatePreferencesDto {
    @IsOptional()
    @IsIn(['light', 'dark', 'system'])
    theme?: string;

    @IsOptional()
    @IsUUID()
    defaultPersonaId?: string;

    @IsOptional()
    @IsString()
    defaultPersonaName?: string;

    @IsOptional()
    @ValidateNested()
    notifications?: NotificationPreferencesDto;

    @IsOptional()
    @ValidateNested()
    sidebar?: SidebarPreferencesDto;
}
```

**Step 5: Service implementation**

```typescript
async updatePreferences(
    userId: string,
    updates: UpdatePreferencesDto,
): Promise<Record<string, any>> {
    const user = await this.findById(userId);
    user.preferences = { ...user.preferences, ...updates };
    await this.repository.save(user);
    return user.preferences;
}
```

### 4.5 API Contract

**GET /api/users/preferences**

Response (200):

```json
{
  "theme": "dark",
  "defaultPersonaId": "uuid-here",
  "defaultPersonaName": "Legal Expert",
  "notifications": {
    "email": true,
    "inApp": true
  },
  "sidebar": {
    "defaultTab": "recent",
    "sortOrder": "recent"
  }
}
```

**PUT /api/users/preferences**

Request (partial update):

```json
{
  "theme": "dark",
  "sidebar": {
    "defaultTab": "favorites"
  }
}
```

Response (200): Full preferences object after merge.

### 4.6 Testing — DONE

Unit tests in `user-preferences.spec.ts` (8 tests):
- `getPreferences` returns empty object when no preferences set
- `getPreferences` returns existing preferences
- `getPreferences` throws NotFoundException for unknown user
- `getPreferences` defaults to `{}` when preferences is null
- `updatePreferences` merges partial updates into existing
- `updatePreferences` sets preferences on first update
- `updatePreferences` persists merged result
- `updatePreferences` throws NotFoundException for unknown user

DTO validation via `UpdatePreferencesDto` with nested `NotificationPreferencesDto`,
`SidebarPreferencesDto`, `ExportPreferencesDto` — validates theme enum, UUID format,
max lengths. Invalid values rejected at 422 by class-validator.

---

## 5. New Proxy Routes for LRA Endpoints — DONE

All proxy routes implemented, tested, and hardened. Thin passthrough proxies with auth +
ownership verification + forward to LRA.

### 5.1 Required Proxy Routes

| GBBE Route | LRA Route | Spec 009 Task | Status |
|------------|-----------|---------------|--------|
| `POST /api/agent/feedback` | `POST /api/glass-box/feedback` | A2 | **DONE** |
| `GET /api/agent/conversations/:id/stats` | `GET /api/internal/conversations/:id/stats` | A4 | **DONE** |
| `GET /api/agent/conversations/export` | `GET /api/internal/conversations/export` | A6 | **DONE** |
| `GET /api/agent/threads/:id/messages` | `GET /api/glass-box/threads/:id/messages` | A7 | **DONE** |

Additionally implemented:
- **Tools enrichment**: Updated `AgentToolDto` to pass through `long_description`, `status`, `usage_guidance_for_fe`, `example_query`, `domain` from LRA — **DONE**
- **Date filtering**: Added `startDate`/`endDate` query params to `GET /api/conversations` — **DONE**
- **LRA top-level categories**: LRA's `/api/glass-box/tools` response now includes a sorted
  `categories` array at the top level, required by GBBE's `fetchAgentTools` validation — **DONE**

### 5.2 Error Handling — UpstreamHttpError

All four proxy methods in `AgentProxyService` throw a typed `UpstreamHttpError` (instead of
a plain `Error`) when the upstream LRA returns a non-OK response. This carries `statusCode`
and `responseBody` as first-class fields.

The controller catch blocks use `error instanceof UpstreamHttpError && error.statusCode === 404`
instead of the fragile `message.includes('404')` pattern that could false-positive on any
error message containing "404".

```typescript
export class UpstreamHttpError extends Error {
    readonly statusCode: number;
    readonly responseBody: string;
    constructor(statusCode: number, responseBody: string, context: string) { ... }
}
```

### 5.3 Test Coverage

**LRA** (`tests/unit/test_api_tools.py` — 10 tests):
- `test_top_level_categories_array` — asserts sorted `categories` array in response
- `test_categories_match_tools` — asserts categories match those from tool objects

**GBBE** (`agent.controller.spec.ts` — 18 tests total, 12 new):
- `submitFeedback`: success, upstream 404 → NotFoundException, unexpected error → 500
- `getConversationStats`: success, upstream 404 → NotFoundException, unexpected error → 500
- `getThreadMessages`: success with params, success without params, upstream 404 → NotFoundException, unexpected error → 500
- `exportConversations`: success with streamed body, failure with error JSON

### 5.4 Implementation Pattern

All proxy routes follow the existing pattern in `AgentProxyService`:

```typescript
async submitFeedback(body: { ... }): Promise<{ status: string; feedback_id: string }> {
    const response = await fetch(url, { method: 'POST', body: JSON.stringify(body), ... });
    if (!response.ok) {
        throw new UpstreamHttpError(response.status, await response.text(), 'Feedback submission');
    }
    return await response.json();
}
```

**For streaming responses** (export endpoint), the raw `Response` is returned so the
controller can pipe the body to the Express response.

### 5.5 Typed Client Updates

If GBBE uses typed HTTP clients generated from OpenAPI schemas (see `pnpm generate:clients`),
the LRA OpenAPI schema needs updating to include the new endpoints. Then regenerate:

```bash
pnpm generate:clients
```

### 5.6 Date Filtering Passthrough

The `GET /api/agent/conversations` endpoint already proxies to LRA. When Spec 009 A5 adds
`start_date`/`end_date` query params, GBBE should forward them. If the proxy is a generic
passthrough, no GBBE changes needed. If it's typed, add the new params to the typed request.

---

## 6. Dependency Graph

```mermaid
graph TD
    C1["C1: isCustomTitle"] -->|"blocks"| FE_Rename["FE: Chat rename persists"]
    C2["C2: Favorites"] -->|"blocks"| FE_Fav["FE: Favorites filter"]
    C3["C3: User preferences"] -->|"blocks"| FE_Settings["FE: Settings page"]

    Proxy["Proxy routes"] -->|"depends on"| Spec009["Spec 009: LRA endpoints"]

    C1 -.->|"independent"| C2
    C1 -.->|"independent"| C3
    C2 -.->|"independent"| C3
```

All three tasks (C1, C2, C3) are independent of each other and can be implemented in parallel.
The proxy routes depend on Spec 009 LRA endpoints being deployed first.

---

## 7. File Map

All paths relative to `glass-box-be/`.

| Task | Action | File |
|------|--------|------|
| C1+C2 | Modify | `src/features/agent-integration/entities/agent-conversation.entity.ts` — add `isCustomTitle`, `isFavorite` |
| C1+C2 | Create | `src/shared-kernel/database/migrations/1762732000000-AddIsCustomTitleAndIsFavorite.ts` — combined migration with partial index |
| C1 | Modify | `src/features/agent-integration/services/conversation-middleware.service.ts` — guard `finalizeResponse` |
| C1+C2 | Modify | `src/features/agent-integration/services/conversation.service.ts` — `isCustomTitle` on rename, `toggleFavorite()`, `favorite` filter, `mapToDto` |
| C1+C2 | Modify | `src/features/agent-integration/dtos/conversation.dto.ts` — add `isCustomTitle`, `isFavorite` to DTO |
| C2 | Modify | `src/features/agent-integration/controllers/conversation.controller.ts` — `PUT :id/favorite` endpoint, `favorite` query param |
| C1 | Create | `src/features/agent-integration/services/__tests__/conversation-middleware.service.spec.ts` — 6 tests |
| C1+C2 | Create | `src/features/agent-integration/services/__tests__/conversation.service.spec.ts` — 10 tests |
| C3 | Modify | `src/features/user-management/entities/user.entity.ts` — add `preferences` JSONB |
| C3 | Create | `src/shared-kernel/database/migrations/1762733000000-AddUserPreferences.ts` — migration |
| C3 | Modify | `src/features/user-management/controllers/user.controller.ts` — `GET/PUT preferences` endpoints |
| C3 | Create | `src/features/user-management/dtos/user-preferences.dto.ts` — validation DTO with nested objects |
| C3 | Modify | `src/features/user-management/services/user.service.ts` — `getPreferences()`, `updatePreferences()` |
| C3 | Create | `src/features/user-management/services/__tests__/user-preferences.spec.ts` — 8 tests |
| Proxy | Modify | `src/features/agent-integration/controllers/agent.controller.ts` — new proxy routes |
| Proxy | Modify | `src/features/agent-integration/services/agent-proxy.service.ts` — proxy methods + `UpstreamHttpError` |
| Proxy | Create | `src/features/agent-integration/dtos/agent-feedback.dto.ts` — feedback request/response DTOs |
| Proxy | Create | `src/features/agent-integration/dtos/agent-conversation-proxy.dto.ts` — stats/messages DTOs |
| Proxy | Modify | `src/features/agent-integration/dtos/agent-tools.dto.ts` — enriched tool fields |
| Proxy | Modify | `src/features/agent-integration/controllers/__tests__/agent.controller.spec.ts` — 12 new tests |
| LRA | Modify | `src/retrieval_agent/api/routes/tools.py` — added top-level `categories` array |
| LRA | Modify | `tests/unit/test_api_tools.py` — 2 new tests for categories |
