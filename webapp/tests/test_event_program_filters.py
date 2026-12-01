import datetime

from django.test import TestCase
from django.urls import reverse

from webapp.factories import UserProfileFactory
from webapp.models import Event, EventDate, EventTableCategory, PlayArea


class EventProgramFiltersTest(TestCase):
    """The program's filters are chips with a menu at every width (filter_menu_chip, as the
    libraries): each reads its value when on; «Azzera» drops them and keeps the day."""

    def setUp(self):
        self.event = Event.objects.create(
            name="Con", slug="con", creator=UserProfileFactory(), status=Event.PUBLISHED)
        EventDate.objects.create(event=self.event, date=datetime.date(2030, 9, 13))
        self.area = PlayArea.objects.create(event=self.event, name="Cortile")
        PlayArea.objects.create(event=self.event, name="Salone")
        self.category = EventTableCategory.objects.create(event=self.event, name="Wargames")
        EventTableCategory.objects.create(event=self.event, name="Party")
        self.url = reverse('event-program', kwargs={'slug': self.event.slug})

    def test_no_active_filters(self):
        response = self.client.get(self.url)
        self.assertEqual(response.context['active_filter_count'], 0)
        self.assertContains(response, 'popovertarget="filter-area-menu"')
        self.assertContains(response, 'popovertarget="filter-category-menu"')
        self.assertNotContains(response, 'id="program-filters"')  # no more bottom panel
        self.assertNotContains(response, 'id="game-filter-modal"')

    def test_a_single_value_is_no_filter(self):
        PlayArea.objects.exclude(pk=self.area.pk).delete()
        response = self.client.get(self.url)
        self.assertNotContains(response, 'popovertarget="filter-area-menu"')
        self.assertContains(response, 'popovertarget="filter-category-menu"')
        # Chosen through a link, it stays to be removed
        self.assertContains(self.client.get(self.url, {'area': self.area.id}), 'popovertarget="filter-area-menu"')

    def test_active_filters_read_their_value(self):
        response = self.client.get(self.url, {'area': self.area.id, 'category': self.category.id, 'date': '2030-09-13'})
        self.assertEqual(response.context['active_filter_count'], 2)
        html = response.content.decode()
        self.assertIn('</span>Cortile</span>', html)
        self.assertIn('</span>Wargames</span>', html)
        # Each menu's «all» drops just that filter; «Azzera» drops them all, the day stays
        self.assertIn(f'href="?category={self.category.id}&amp;date=2030-09-13"', html)
        self.assertIn('href="?date=2030-09-13"', html)
