from __future__ import annotations

import unittest

from scribe.confluence.errors import ConfluenceError
from scribe.confluence.markup import markdown_to_storage, prepare_body


class MarkdownTests(unittest.TestCase):
    def test_common_blocks_render_to_storage(self) -> None:
        out = markdown_to_storage("# Title\n\nSome **bold** and `code` text.\n\n- one\n  - nested\n- two\n\n1. a\n")
        self.assertIn("<h1>Title</h1>", out)
        self.assertIn("<strong>bold</strong>", out)
        self.assertIn("<code>code</code>", out)
        self.assertIn("<ul><li>one<ul><li>nested</li></ul></li><li>two</li></ul>", out)
        self.assertIn("<ol><li>a</li></ol>", out)

    def test_raw_html_and_unsafe_links_are_neutralized(self) -> None:
        out = markdown_to_storage("<script>x()</script> [go](javascript:alert(1)) [ok](https://example.org/a)")
        self.assertNotIn("<script>", out)
        self.assertIn("&lt;script&gt;", out)
        self.assertNotIn("javascript:", out)
        self.assertIn('<a href="https://example.org/a">ok</a>', out)

    def test_link_destinations_are_not_reformatted_and_output_is_well_formed(self) -> None:
        out = prepare_body('[a *b*](https://example.org/_path_?x=1&y="2")', "markdown")
        self.assertIn('href="https://example.org/_path_?x=1&amp;y=&quot;2&quot;"', out)
        self.assertIn("<em>b</em></a>", out)
        self.assertNotIn("<em>path</em>", out)

    def test_fenced_code_becomes_a_code_macro_and_table_a_table(self) -> None:
        out = markdown_to_storage("```python\nprint('<x>')\n```\n\n| a | b |\n|---|---|\n| 1 | 2 |\n")
        self.assertIn('<ac:structured-macro ac:name="code">', out)
        self.assertIn("print('<x>')", out)
        self.assertIn("<th>a</th>", out)
        self.assertIn("<td>2</td>", out)

    def test_every_markdown_output_is_well_formed(self) -> None:
        text = "# T\n\n> quote & more\n\n---\n\ntext_with_under_scores and a * b\n\n```\n]]>\n```\n"
        prepare_body(text, "markdown")  # validates by round-tripping through the storage check


class StorageTests(unittest.TestCase):
    def test_nested_emphasis_is_well_formed_and_accepted(self) -> None:
        for source in ("**bold *italic***", "***both***", "__bold _italic___", "*a **b***"):
            with self.subTest(source=source):
                storage = prepare_body(source, "markdown")
                self.assertIn("<strong>", storage)
                self.assertIn("<em>", storage)

    def test_accepts_confluence_macros_and_html_entities(self) -> None:
        body = (
            "<p>a&nbsp;b</p>"
            '<ac:structured-macro ac:name="info"><ac:rich-text-body><p>x</p></ac:rich-text-body></ac:structured-macro>'
        )
        self.assertEqual(prepare_body(body, "storage"), body)

    def test_rejects_malformed_doctype_empty_and_oversize(self) -> None:
        for bad in ("<p>open", "<!DOCTYPE x><p>a</p>", '<!ENTITY x "y"><p>a</p>', "  "):
            with self.assertRaises(ConfluenceError, msg=bad):
                prepare_body(bad, "storage")
        with self.assertRaises(ConfluenceError):
            prepare_body("<p>" + "a" * (1024 * 1024) + "</p>", "storage")
        with self.assertRaises(ConfluenceError):
            prepare_body("x", "html")
