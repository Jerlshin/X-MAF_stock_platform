"""The evidence and sentiment contracts import without a path bridge.

The absorbed sentiment project used to ship its own schema package reachable
only through a sys.path insertion. Both contracts now live in `contracts/`, and
this asserts they are importable by their real names.
"""

import unittest


class ContractImportTests(unittest.TestCase):
    def test_evidence_and_sentiment_contracts_are_directly_importable(self):
        from investment_research.contracts.evidence import IngestedSignal, IngestionRequest
        from investment_research.contracts.sentiment import (
            SentimentAlphaFactor,
        )

        self.assertIsNotNone(IngestedSignal)
        self.assertIsNotNone(IngestionRequest)
        self.assertIsNotNone(SentimentAlphaFactor)


if __name__ == "__main__":
    unittest.main()
