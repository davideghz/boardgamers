import json

from django.test import TestCase
from django.urls import reverse
from django.utils import translation
from django.utils.translation import pgettext

from webapp.models import EventTableCategory, PhysicalTable, PlayArea
from webapp.services.ui_personas import seed_ui_personas


class OrderedItemsTest(TestCase):
    """The play areas and stations of a location and of an event, and an event's table categories,
    are one page (manage/ordered_items.html): the list to reorder and remove, the form to add one at
    the end. Only who manages the owner gets in, and the order touches only the owner's rows."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()
        cls.stand = cls.data.tables['fair'].event  # the shop's stand at the fair: spaces of its own
        cls.negozio = cls.data.negozio

    def pages(self):
        """(page, delete, reorder URL names, owner, its rows, a valid add form) for each list."""
        stand, negozio = self.stand, self.negozio
        return [
            ('event-manage-areas', 'event-manage-area-delete', 'event-manage-areas-reorder', stand, stand.play_areas,
             {'name': 'Padiglione C'}),
            ('event-manage-stations', 'event-manage-station-delete', 'event-manage-stations-reorder', stand,
             stand.physical_tables, {'name': 'Stand C1'}),
            ('event-manage-categories', 'event-manage-category-delete', 'event-manage-categories-reorder', stand,
             stand.table_categories, {'name': 'Party game'}),
            ('location-manage-areas', 'location-manage-area-delete', 'location-manage-areas-reorder', negozio,
             negozio.play_areas, {'name': 'Cantina'}),
            ('location-manage-stations', 'location-manage-station-delete', 'location-manage-stations-reorder', negozio,
             negozio.physical_tables, {'name': 'Tavolo 9', 'is_visible': 'on'}),
        ]

    def test_the_manager_lists_adds_removes_and_reorders(self):
        self.client.force_login(self.data.manager.user)
        for page, delete, reorder, owner, rows, data in self.pages():
            with self.subTest(page):
                url = reverse(page, args=[owner.slug])
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertTemplateUsed(response, 'manage/ordered_items.html')
                self.assertEqual(list(response.context['items']), list(rows.all()))
                self.assertIn(owner.name, response.context['meta'].title)  # the tab says whose

                last = max([row.order for row in rows.all()], default=0)
                self.assertRedirects(self.client.post(url, data), url)
                added = rows.get(name=data['name'])
                self.assertEqual(added.order, last + 1)  # at the end

                first, *rest = rows.all()
                ids = [row.pk for row in [*rest, first]]
                response = self.client.post(reverse(reorder, args=[owner.slug]), content_type='application/json',
                                            data=json.dumps({'items': [{'id': pk, 'order': i + 1} for i, pk in enumerate(ids)]}))
                self.assertEqual(response.json(), {'success': True})
                self.assertEqual([row.pk for row in rows.order_by('order')], ids)
                bad = self.client.post(reverse(reorder, args=[owner.slug]), content_type='application/json', data='{')
                self.assertEqual(bad.status_code, 400)

                self.assertRedirects(self.client.post(reverse(delete, args=[owner.slug, added.pk])), url)
                self.assertFalse(rows.filter(pk=added.pk).exists())

    def test_the_order_touches_only_the_owners_rows(self):
        self.client.force_login(self.data.manager.user)
        foreign = [PlayArea.objects.create(location=self.data.circolo, name='Altrove', order=3),
                   PhysicalTable.objects.create(location=self.data.circolo, name='Altrove', order=3),
                   EventTableCategory.objects.create(event=self.data.event, name='Altrove', order=3)]
        for (page, delete, reorder, owner, rows, data), other in zip(
                [self.pages()[3], self.pages()[4], self.pages()[2]], foreign):
            with self.subTest(page):
                self.client.post(reverse(reorder, args=[owner.slug]), content_type='application/json',
                                 data=json.dumps({'items': [{'id': other.pk, 'order': 99}]}))
                self.client.post(reverse(delete, args=[owner.slug, other.pk]))
                other.refresh_from_db()
                self.assertEqual(other.order, 3)

    def test_only_its_managers_get_in(self):
        for persona in ('player', 'member'):
            self.client.force_login(self.data.profile(persona).user)
            for page, delete, reorder, owner, rows, data in self.pages():
                with self.subTest(persona=persona, page=page):
                    self.assertIn(self.client.get(reverse(page, args=[owner.slug])).status_code, (403, 404))
                    response = self.client.post(reverse(reorder, args=[owner.slug]), content_type='application/json',
                                                data=json.dumps({'items': []}))
                    self.assertIn(response.status_code, (403, 404))

    def test_the_locations_stations_hide_and_edit(self):
        """Only a location's stations can be hidden, have an edit page and the games to assign."""
        self.client.force_login(self.data.manager.user)
        station = self.negozio.physical_tables.first()
        PhysicalTable.objects.filter(pk=station.pk).update(is_visible=False)
        html = self.client.get(reverse('location-manage-stations', args=[self.negozio.slug])).content.decode()
        self.assertIn(reverse('location-manage-station-edit', args=[self.negozio.slug, station.pk]), html)
        self.assertIn(reverse('location-manage-station-assignment', args=[self.negozio.slug]), html)
        self.assertIn('name="is_visible"', html)
        with translation.override('it'):
            self.assertIn(pgettext('station', 'Hidden'), html)
        html = self.client.get(reverse('event-manage-stations', args=[self.stand.slug])).content.decode()
        self.assertNotIn('name="is_visible"', html)
        self.assertNotIn('/edit/', html.split('id="ordered-items"')[1].split('</ul>')[0])
