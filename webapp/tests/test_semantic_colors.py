import re
from pathlib import Path

from django.test import SimpleTestCase

TEMPLATES = Path(__file__).resolve().parent.parent / 'templates'

#: Raw palette colors with a semantic token instead (warning, danger, success, the button component),
#: which keeps the dark theme right: base.html has no dark override for them any more
RAW_COLOR = re.compile(r'\b(?:[a-z:]+:)?(?:text|bg|border|ring)-(?:red|amber|orange|green)-\d{2,3}\b|hover:bg-slate-700')


class SemanticColorsTest(SimpleTestCase):
    def test_no_raw_colors(self):
        for path in sorted(TEMPLATES.rglob('*.html')):
            with self.subTest(path.relative_to(TEMPLATES).as_posix()):
                self.assertEqual(RAW_COLOR.findall(path.read_text()), [])

    def test_forms_error_inputs(self):
        from webapp import forms
        self.assertEqual(RAW_COLOR.findall(forms._TW_INPUT_ERR), [])
