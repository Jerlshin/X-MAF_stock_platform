"""The HTTP application, its routers, and the isolated report worker.

Route paths, query parameters, status codes, and payload keys are an external
contract — the checked-in UI is a client. `tests/test_http_surface.py` pins
them so a refactor cannot quietly rename one.
"""
