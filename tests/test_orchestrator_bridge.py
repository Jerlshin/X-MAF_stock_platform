import unittest


class OrchestratorBridgeTests(unittest.TestCase):
    def test_xmaf_contracts_are_directly_importable_without_a_path_bridge(self):
        from investment_research.xmaf.connectors.schemas import IngestedSignal, IngestionRequest
        from investment_research.xmaf.state_machine.nodes.sentiment_node.schemas import (
            SentimentAlphaFactor,
        )

        self.assertIsNotNone(IngestedSignal)
        self.assertIsNotNone(IngestionRequest)
        self.assertIsNotNone(SentimentAlphaFactor)


if __name__ == "__main__":
    unittest.main()
