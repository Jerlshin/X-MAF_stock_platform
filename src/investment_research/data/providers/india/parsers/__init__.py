"""Pure IndianAPI response parsers.

Every function here is side-effect free: payload in, records and warnings out.
That keeps them testable against captured fixtures with no client, no database
and no network, and it means a parser change can be replayed over stored raw
payloads without spending provider credits.
"""
