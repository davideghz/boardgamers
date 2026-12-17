"""A double click on "Create event" creates one event, and both requests land on its page."""

import threading
import time
from datetime import timedelta
from unittest.mock import patch

from django.db import connection
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from webapp.factories import LocationFactory, UserProfileFactory
from webapp.models import Event


def event_data(**data):
    return {'name': 'Domenica in Anonima', 'type': Event.Type.GAME_NIGHT, 'description': '',
            'date': (timezone.localdate() + timedelta(days=3)).isoformat(),
            'opening_time': '18:00', 'closing_time': '23:00', **data}


class RepeatedEventCreateTest(TestCase):
    def setUp(self):
        self.manager = UserProfileFactory()
        self.location = LocationFactory(creator=self.manager)
        self.client.force_login(self.manager.user)
        self.url = reverse('location-event-create', args=[self.location.slug])

    def test_the_button_says_it_is_creating(self):
        response = self.client.get(self.url)
        self.assertContains(response, 'data-busy-submit')
        self.assertContains(response, 'Creazione in corso…')

    def test_the_same_event_sent_twice_is_created_once(self):
        first = self.client.post(self.url, event_data())
        second = self.client.post(self.url, event_data())

        event = Event.objects.get()
        self.assertEqual(event.dates.count(), 1)
        self.assertRedirects(second, reverse('event-manage', args=[event.slug]))
        self.assertEqual(first.url, second.url)

    def test_times_left_empty_are_the_same_event_too(self):
        for _ in range(2):
            self.client.post(self.url, event_data(opening_time='', closing_time=''))

        self.assertEqual(Event.objects.count(), 1)

    def test_the_same_name_on_another_day_is_another_event(self):
        self.client.post(self.url, event_data())
        self.client.post(self.url, event_data(date=(timezone.localdate() + timedelta(days=10)).isoformat()))

        self.assertEqual(Event.objects.count(), 2)

    def test_the_same_event_later_is_another_event(self):
        self.client.post(self.url, event_data())
        Event.objects.update(created_at=timezone.now() - timedelta(minutes=5))
        self.client.post(self.url, event_data())

        self.assertEqual(Event.objects.count(), 2)


class ConcurrentEventCreateTest(TransactionTestCase):
    def test_a_double_click_creates_one_event(self):
        manager = UserProfileFactory()
        url = reverse('location-event-create', args=[LocationFactory(creator=manager).slug])
        clients = [Client(raise_request_exception=False) for _ in range(2)]
        for client in clients:
            client.force_login(manager.user)
        inserted = threading.Event()
        responses, save = {}, Event.save

        def slow_save(event, *args, **kwargs):
            save(event, *args, **kwargs)
            inserted.set()
            time.sleep(0.5)  # not committed yet: the second request starts here

        def post(index):
            try:
                responses[index] = clients[index].post(url, event_data())
            finally:
                connection.close()

        with patch.object(Event, 'save', slow_save):
            threads = [threading.Thread(target=post, args=(index,)) for index in range(2)]
            threads[0].start()
            self.assertTrue(inserted.wait(10))
            threads[1].start()
            for thread in threads:
                thread.join(20)

        event = Event.objects.get()
        self.assertEqual([responses[index].status_code for index in range(2)], [302, 302])
        self.assertEqual({response.url for response in responses.values()},
                         {reverse('event-manage', args=[event.slug])})
