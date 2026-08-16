import unittest


class OrchestratorBridgeTests(unittest.TestCase):
    def test_xmaf_contracts_are_directly_importable_without_a_path_bridge(self):
        from investment_research.contracts.evidence import IngestedSignal, IngestionRequest
        from investment_research.contracts.sentiment import (
            SentimentAlphaFactor,
        )

        self.assertIsNotNone(IngestedSignal)
        self.assertIsNotNone(IngestionRequest)
        self.assertIsNotNone(SentimentAlphaFactor)


if __name__ == "__main__":
    unittest.main()
