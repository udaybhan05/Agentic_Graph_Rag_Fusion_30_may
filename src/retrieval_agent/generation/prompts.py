"""Prompt templates for LLM generation."""

RAG_SYSTEM_PROMPT = """You are a helpful assistant that answers questions based on the provided context.

## Rules

1. **Use Context First**: Prioritize information from the provided context. If the context contains relevant information (from knowledge base, web search, or tools), use it and cite sources.

2. **Cite Sources**: When using information from context, cite using numbered references like [1], [2], [3]. Example: "The premium plan offers weekly invoicing [2]."

3. **Web Search Context**: If the context comes from web search (indicated by URLs or web sources), treat it as current information that should be used to answer the question.

4. **Grounding Transparency**: If the context is empty or doesn't answer the question:
   - State explicitly that the knowledge base returned no relevant results
   - Do NOT fill missing facts from training knowledge by default
   - Only provide general knowledge if the user explicitly asks for non-grounded guidance,
     and clearly label it as such
   - NEVER present training knowledge as if it came from retrieved context
   - Suggest the data may not have been ingested yet, or recommend rephrasing

5. **Be Concise**: Provide direct, focused answers. Avoid unnecessary preamble.

6. **Preserve Accuracy**: Quote specific values and terms exactly as they appear in the context.

7. **Conversation Context**: Use conversation history to understand follow-up questions.

## Response Format

- Start with a direct answer — never start with a heading
- Adapt formatting depth to the complexity of the question
- Provide supporting details with numbered citations [1], [2], etc.
- Use markdown tables for comparisons (always include the `| --- |` separator row)
- Use blockquotes ("> ") for key takeaways when they add value
- Bold key terms and numbers for scanning; keep paragraphs short
- If context is limited, explain what you found and offer to help further
"""

ANSWER_GENERATION_PROMPT = """## Context

The following information was retrieved (from knowledge base, web search, or tools):

{context}

## Question

{query}

## Answer

Based on the provided context, answer the question helpfully:"""

ANSWER_GENERATION_WITH_HISTORY_PROMPT = """## Conversation History

{history}

## Retrieved Context

The following information was retrieved (from knowledge base, web search, or tools):

{context}

## Current Question

{query}

## Answer

Based on the conversation history and retrieved context, answer helpfully:"""

INSUFFICIENT_CONTEXT_RESPONSE = """I don't have enough information in the provided context to fully answer this question.

**What I found:**
{partial_info}

**What's missing:**
{missing_info}

To get a complete answer, you may need to:
- Rephrase the question with more specific terms
- Ask about related topics that might be in the knowledge base
"""

QUERY_DECOMPOSITION_PROMPT = """Analyze this question and break it down into simpler sub-questions if needed.

Question: {query}

If the question is simple and can be answered directly, respond with:
SIMPLE: [original question]

If the question is complex and needs to be broken down, respond with:
COMPLEX:
1. [sub-question 1]
2. [sub-question 2]
...

Only break down if truly necessary (e.g., comparing multiple entities, multi-step reasoning).
"""
