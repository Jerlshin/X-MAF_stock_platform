"""Runtime kernel: filesystem layout, environment, settings, and primitives.

This layer knows nothing about equities, markets, providers, or scoring. It may
import only the standard library, which is what allows every other boundary to
be imported in isolation.
"""
