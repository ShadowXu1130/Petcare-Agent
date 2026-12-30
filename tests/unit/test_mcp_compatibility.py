from unittest import TestCase

from backend.app.services.mcp_compatibility import compare_schema


class MCPCompatibilityTests(TestCase):
    def test_ignores_nested_sdk_titles_but_keeps_schema_field_names(self):
        old = {
            "$defs": {
                "title": {
                    "title": "A generated title",
                    "properties": {"title": {"title": "Title", "type": "string"}},
                }
            }
        }
        new = {"$defs": {"title": {"properties": {"title": {"type": "string"}}}}}
        self.assertEqual(compare_schema(old, new, output=True), [])
        new["$defs"]["title"]["properties"]["title"]["type"] = "integer"
        self.assertEqual(compare_schema(old, new, output=True)[0].severity, "review")

    def test_keeps_literal_title_assertions_inside_alternatives(self):
        old = {"anyOf": [{"const": {"title": "old"}}]}
        new = {"anyOf": [{"const": {"title": "new"}}]}
        self.assertEqual(compare_schema(old, new)[0].path, "$.anyOf")
