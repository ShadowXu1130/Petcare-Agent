# Agent nodes

This directory contains small, single-purpose steps in the agent workflow. `event_extractor.py` defines the extractor contract, a deterministic parser, and model adapters for Gemini's OpenAI-compatible endpoint and other compatible providers.

`../react_graph.py` now defines explicit supervisor, model, tools, and finalizer nodes for both MCP agent response modes. The supervisor routes to a knowledge or household-record specialist; both JSON and SSE routes use the same permission-bounded ReAct subgraph. Nodes have explicit inputs and outputs, avoid hidden database writes, and leave authorization, allowlists, result sanitization, and SSE rendering in the application service.
