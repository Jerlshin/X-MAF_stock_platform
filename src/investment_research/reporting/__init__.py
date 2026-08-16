"""Presentation (boundary B6): turn a scored state into something readable.

One typed view feeds retail, analyst, API, and PDF. The audience changes how
much detail is shown; it never changes a score, a label, or a digest.

**No I/O of any kind.** Not a database read, not a provider construction, not a
network call. A renderer that can fetch mid-render is not a deterministic
function of the state it was handed, which would break both replay and the
golden-view contract. Evidence a report needs is gathered by `pipeline/` and
passed in.
"""
