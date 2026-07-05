"""CareRoute AI layer.

``ai.llm``     — thin DeepSeek (OpenAI-compatible) JSON-mode client. Reads the
                 API key in a fixed order (``DEEPSEEK_API_KEY`` env var,
                 ``data/deepseek_key.txt``, then an optional ``DEEPSEEK_KEY_FILE``
                 path) and never logs/prints it. Every network call is wrapped
                 so failures degrade to ``None`` instead of raising.
``ai.extract`` — note text -> routing constraints. Deterministic regex/rule
                 based extraction is the default and fully offline; it can
                 optionally be preceded by a live DeepSeek call (``use_llm``)
                 that falls back to the same rules on any failure.
"""
