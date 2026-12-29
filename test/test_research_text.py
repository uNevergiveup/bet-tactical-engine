"""Limpieza de imágenes y fuente real de los informes de research (2026-12-13)."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bet_engine.analytics import research_text as rt  # noqa: E402


class StripImagesTests(unittest.TestCase):
    def test_gemini_export_with_reference_images(self) -> None:
        b64 = "iVBORw0KGgo" + "A" * 4000
        text = (f"# Informe\n\nHecho 1.\n\n![][image1]\n\nHecho 2 ![](data:image/png;base64,{b64}) fin.\n\n"
                f"[image1]: <data:image/png;base64,{b64}>\n[image2]: <data:image/jpeg;base64,{b64}>\n")
        clean, removed = rt.strip_images(text)
        self.assertNotIn("base64", clean)
        self.assertNotIn("![", clean)
        self.assertIn("Hecho 1.", clean)
        self.assertIn("Hecho 2", clean)
        self.assertGreaterEqual(removed["imagenes"], 4)
        self.assertGreater(removed["caracteres"], 8000)

    def test_keeps_normal_links_and_text(self) -> None:
        text = "Fuente: [BBC](https://bbc.co.uk/x) y **negrita** con `código` y una tabla\n| a | b |\n|---|---|\n| 1 | 2 |\n"
        clean, removed = rt.strip_images(text)
        self.assertEqual(clean, text)
        self.assertEqual(removed["imagenes"], 0)

    def test_inline_remote_image_and_html(self) -> None:
        clean, removed = rt.strip_images('A ![logo](https://x.com/a.png "t") B <img src="x.png" alt="y"> C')
        self.assertEqual(" ".join(clean.split()), "A B C")
        self.assertEqual(removed["imagenes"], 2)

    def test_large_input_is_fast(self) -> None:
        big = "texto\n" + "![](data:image/png;base64," + "A" * 3_000_000 + ")\nfin"
        clean, removed = rt.strip_images(big)
        self.assertEqual(clean.strip(), "texto\n\nfin".strip())
        self.assertEqual(removed["imagenes"], 1)


class CleanLinksTests(unittest.TestCase):
    """Enlaces tal como llegan al copiar del chat de DeepSeek (El Geish–Ceramica, 2026-12-28)."""

    def test_nested_and_bold(self) -> None:
        text = ("- [Youm7, 26-12-**2026**](https://[www.youm7.com/story/**2026**/12/رابطة/**7669544**]"
                "(https://www.youm7.com/story/**2026**/12/رابطة/**7669544**)) — sanción\n"
                "- [Al Ahly](https://new.el-ahly.com/pages/news?aid=**218055**) — **50.000** EGP\n")
        out, fixed = rt.clean_links(text)
        self.assertEqual(fixed, 2)
        self.assertIn("](https://www.youm7.com/story/2026/12/رابطة/7669544) — sanción", out)
        self.assertIn("](https://new.el-ahly.com/pages/news?aid=218055) — **50.000** EGP", out)
        self.assertNotIn("\x00", out)

    def test_good_links_untouched(self) -> None:
        text = "[BBC](https://bbc.co.uk/x) y [A](<https://a.com/b>) **negrita** https://c.com\n"
        self.assertEqual(rt.clean_links(text), (text, 0))

    def test_truncated_url_is_not_a_valid_citation(self) -> None:
        from bet_engine.context.research_parser import parse_research_identity_and_metadata as parse

        parsed = parse("[A](https://www.fotmob.com/match/...) [B](https://b.com/nota)")
        self.assertEqual(parsed["citation_urls"], ["https://b.com/nota"])
        self.assertEqual(parsed["invalid_citation_urls"], ["https://www.fotmob.com/match/..."])


class SourceTests(unittest.TestCase):
    def test_normalize(self) -> None:
        self.assertEqual(rt.normalize_source("Gemini Deep Research"), "gemini")
        self.assertEqual(rt.normalize_source("  PERPLEXITY AI "), "perplexity")
        self.assertEqual(rt.normalize_source("DeepSeek (web)"), "deepseek")
        self.assertEqual(rt.normalize_source(""), rt.SOURCE_UNDECLARED)
        self.assertEqual(rt.normalize_source("Mi Herramienta"), "mi_herramienta")

    def test_declared_source_prefers_fuente_real(self) -> None:
        text = "fixture_id: 1\nfuente: Perplexity\nfuente_real: deepseek\n\n# x"
        self.assertEqual(rt.declared_source(text), "deepseek")
        self.assertEqual(rt.declared_source("fixture_id: 1\n\nsin fuente"), None)
        self.assertEqual(rt.declared_source("**fuente:** Gemini Deep Research\n\n# x"), "gemini")
        self.assertEqual(rt.declared_source("- Fuente: Perplexity\n"), "perplexity")
        body = "\n" * 20 + "Fuente: BBC"  # una línea del cuerpo no cuenta
        self.assertEqual(rt.declared_source("# Informe\n" + body), None)

    def test_set_source_header(self) -> None:
        text = "fixture_id: 1\nevent_id: 2\nprovider: gemini\n\n# Informe"
        out = rt.set_source_header(text, "DeepSeek")
        self.assertEqual(out, "fixture_id: 1\nevent_id: 2\nprovider: gemini\nfuente_real: deepseek\n\n# Informe")
        self.assertEqual(rt.set_source_header(out, "perplexity").count("fuente_real:"), 1)
        self.assertTrue(rt.set_source_header("# solo texto", "gemini").startswith("fuente_real: gemini"))


if __name__ == "__main__":
    unittest.main()
