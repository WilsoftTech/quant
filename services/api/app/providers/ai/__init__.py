"""Text-model adapters for AI market intelligence (Phase 08, docs/decisions/0020).

A model receives a fact sheet and returns text. It has no tools, no write access and no route to
any other provider. Adapters exist for a local Ollama server and for OpenAI (cloud, only when
``AI_PROVIDER=openai`` is set explicitly).
"""
