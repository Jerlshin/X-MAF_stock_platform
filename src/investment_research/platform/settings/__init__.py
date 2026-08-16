"""Typed settings objects.

Configuration is read here and nowhere else. Scattered `os.getenv` calls make
deployment topology impossible to reason about and let a library import quietly
depend on the process environment.

Centralising *reads* must never rename a variable: every documented environment
variable keeps its exact name.
"""
