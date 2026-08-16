"""Sentiment cascade: deterministic triage, optional FinBERT, optional LLM, fusion.

A missing optional model must record a fallback and stay neutral — it must
never trigger a download. That is a cache-first requirement, not a performance
one.
"""
