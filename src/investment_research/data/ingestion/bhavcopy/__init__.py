"""NSE bhavcopy acquisition, normalisation, and canonical import.

These modules are runtime-critical ingestion, not offline dataset tooling:
`india_pipeline` chains download -> parquet build -> canonical SQL import. They
were misfiled under data/fundamental/ alongside genuinely offline research code.
"""
