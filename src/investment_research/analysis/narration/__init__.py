"""LLM narration clients and prompt construction.

Narration explains a score in prose. It never computes one: an explanation that
could change a published number would break both replay determinism and the
presentation/scoring separation.
"""
