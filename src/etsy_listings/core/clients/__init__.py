"""The outside world: one subpackage per API this tool talks to, each with
narrow HTTP clients returning pydantic models, and an in-memory fake that
overrides every method of each.

Exports nothing itself: import from the API's own package.
"""
