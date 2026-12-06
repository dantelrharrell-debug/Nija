import unittest

from bot.ecel_execution_compiler import CompileRequest, ContractSchemaMap, ECELExecutionCompiler


class TestKrakenNativeSymbolCoreV429(unittest.TestCase):
    def test_known_kraken_legacy_ids_normalize_to_existing_contracts(self):
        cases = {
            "XETHZUSD": "ETH-USD",
            "XXBTZUSD": "XBT-USD",
            "XXRPZUSD": "XRP-USD",
        }
        schema = ContractSchemaMap()
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                normalized = ECELExecutionCompiler._normalize_symbol(raw, "kraken")
                self.assertEqual(normalized, expected)
                self.assertIsNotNone(
                    schema.get_rule("kraken", normalized),
                    "legacy alias must reuse an existing canonical ECEL contract",
                )

    def test_xethzusd_compiles_against_existing_eth_rule(self):
        compiler = ECELExecutionCompiler()
        compiler.schema._live_refresh_enabled = False
        result = compiler.compile(
            CompileRequest(
                broker="kraken",
                symbol="XETHZUSD",
                side="buy",
                order_type="MARKET",
                desired_notional_usd=28.75,
                price_hint_usd=2500.0,
            )
        )
        self.assertTrue(result.accepted, result.reason)
        self.assertEqual(result.symbol, "ETH-USD")
        self.assertEqual(result.rule.symbol, "ETH-USD")

    def test_unknown_kraken_native_id_remains_fail_closed(self):
        compiler = ECELExecutionCompiler()
        compiler.schema._live_refresh_enabled = False
        result = compiler.compile(
            CompileRequest(
                broker="kraken",
                symbol="XFOOZUSD",
                side="buy",
                order_type="MARKET",
                desired_notional_usd=28.75,
                price_hint_usd=1.0,
            )
        )
        self.assertFalse(result.accepted)
        self.assertEqual(result.reason, "NO_CONTRACT_RULE")

    def test_kraken_mapping_does_not_leak_to_other_brokers(self):
        self.assertEqual(
            ECELExecutionCompiler._normalize_symbol("XETHZUSD", "coinbase"),
            "XETHZ-USD",
        )


    def test_contract_schema_refresh_does_not_follow_redirect(self):
        from email.message import Message
        from io import BytesIO
        from unittest.mock import patch
        from urllib.request import HTTPSHandler
        from urllib.response import addinfourl

        endpoint = "https://api.kraken.com/0/public/AssetPairs"
        visited = []

        def fixture_https(_handler, request):
            visited.append(request.full_url)
            headers = Message()
            if request.full_url == endpoint:
                headers["Location"] = "https://example.invalid/fixture"
                response = addinfourl(BytesIO(), headers, request.full_url, 302)
            else:
                response = addinfourl(BytesIO(b'{"fixture": true}'), headers, request.full_url, 200)
            response.msg = ""
            return response

        schema = ContractSchemaMap()
        with patch.object(HTTPSHandler, "https_open", fixture_https):
            self.assertIsNone(schema._fetch_json(endpoint))
        self.assertEqual(visited, [endpoint])


if __name__ == "__main__":
    unittest.main()
