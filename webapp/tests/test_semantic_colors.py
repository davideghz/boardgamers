import re
from pathlib import Path

from django.test import SimpleTestCase

TEMPLATES = Path(__file__).resolve().parent.parent / 'templates'

#: Raw palette colors with a semantic token instead (warning, danger, the button component), which
#: keeps the dark theme right without base.html's overrides
RAW_COLOR = re.compile(r'\b(?:[a-z:]+:)?(?:text|bg|border|ring)-(?:red|amber|orange|green)-\d{2,3}\b|hover:bg-slate-700')

#: Templates already moved to the tokens: the event and festival forms and their partials, an
#: event's public page and its banners, the spaces of an event and of a location
CLEAN = [
    'events/_form_actions.html', 'events/_form_field.html', 'events/_location_event_schedule_fields.html',
    'partials/_event_venue.html', 'events/location_event_form.html', 'events/event_manage_data.html',
    'festivals/edit.html', 'festivals/create_initiative.html',
    'events/event_detail.html', 'events/_status_banner.html', 'events/_event_participants.html',
    'events/event_manage_areas.html', 'events/event_manage_physical_tables.html',
    'events/event_manage_categories.html', 'locations/location_manage_areas.html',
    'locations/location_manage_stations.html',
]


class SemanticColorsTest(SimpleTestCase):
    def test_no_raw_colors(self):
        for name in CLEAN:
            with self.subTest(name):
                self.assertEqual(RAW_COLOR.findall((TEMPLATES / name).read_text()), [])
