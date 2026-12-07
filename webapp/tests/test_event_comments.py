from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse

from webapp.models import Comment, Notification
from webapp.services.tables import COMMENT_BADGE_MANAGER, COMMENT_BADGE_ORGANIZER
from webapp.services.ui_personas import seed_ui_personas
from webapp.tests.test_location_table_access import italian

LOCKED_NOTE = 'Only the participants and the managers can comment on this event.'


class EventCommentsTest(TestCase):
    """An event's page has comments when its managers turn them on (`comments_enabled`, off by
    default), as a table's: its participants, its author and its managers write them, everyone
    reads them. They notify nobody yet."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()
        cls.event = cls.data.event  # Evento Demo, comments on: the Player attends, the Manager runs the shop
        cls.url = reverse('event_detail', args=[cls.event.slug])

    def login(self, persona):
        self.client.logout()
        if persona:
            self.client.force_login(self.data.profile(persona).user)

    def post_comment(self, content='Ci vediamo lì'):
        return self.client.post(self.url, {'comment_form': '', 'content': content})

    def test_participants_and_managers_comment(self):
        for persona in ('player', 'manager'):
            with self.subTest(persona=persona):
                self.login(persona)
                response = self.client.get(self.url)
                self.assertContains(response, 'name="comment_form"')
                self.assertNotContains(response, italian(LOCKED_NOTE))
                self.assertRedirects(self.post_comment(f'Ciao da {persona}'), self.url)
                self.assertTrue(Comment.objects.filter(
                    event=self.event, table=None, author=self.data.profile(persona)).exists())
        self.assertFalse(Notification.objects.filter(event=self.event).exists())

    def test_others_read_but_cannot_comment(self):
        Comment.objects.create(event=self.event, author=self.data.player, content='Porto il mio gioco')
        for persona in (None, 'newcomer', 'member', 'organizer', 'admin'):
            with self.subTest(persona=persona):
                self.login(persona)
                response = self.client.get(self.url)
                self.assertContains(response, 'Porto il mio gioco')
                self.assertNotContains(response, 'name="comment_form"')
                self.assertContains(response, italian(LOCKED_NOTE))
                self.assertEqual(self.post_comment('Non autorizzato').status_code, 403)
        self.assertEqual(self.event.comments.count(), 1)

    def test_attending_lets_one_comment(self):
        self.login('newcomer')
        self.event.participants.create(user_profile=self.data.newcomer)
        self.assertContains(self.client.get(self.url), 'name="comment_form"')
        self.assertRedirects(self.post_comment(), self.url)

    def test_author_and_managers_have_a_badge(self):
        for persona in ('manager', 'player'):
            Comment.objects.create(event=self.event, author=self.data.profile(persona), content='Ciao')
        response = self.client.get(self.url)
        # The Manager created the event and runs the shop: its organizer first
        self.assertEqual({c.author_id: c.badge for c in response.context['comments']}, {
            self.data.manager.id: COMMENT_BADGE_ORGANIZER,
            self.data.player.id: None,
        })
        self.assertContains(response, '>Organizzatore</span>')

        # A comment by a manager who did not create the event
        self.event.organizer_location.managers.add(self.data.member)
        Comment.objects.create(event=self.event, author=self.data.member, content='Ciao')
        response = self.client.get(self.url)
        self.assertEqual(
            {c.author_id: c.badge for c in response.context['comments']}[self.data.member.id], COMMENT_BADGE_MANAGER)

    def test_author_deletes_and_comes_back_to_the_event(self):
        comment = Comment.objects.create(event=self.event, author=self.data.player, content='Ciao')
        self.login('player')
        response = self.client.post(reverse('comment-delete', args=[comment.uuid]))
        self.assertRedirects(response, self.url)
        self.assertFalse(Comment.objects.filter(pk=comment.pk).exists())

    def test_off_by_default_no_comments_and_no_posting(self):
        event = self.data.open_day  # Pomeriggio Demo: a new event's defaults
        self.assertFalse(event.comments_enabled)
        Comment.objects.create(event=event, author=self.data.manager, content='Commento nascosto')
        url = reverse('event_detail', args=[event.slug])
        for persona in (None, 'manager'):
            with self.subTest(persona=persona):
                self.login(persona)
                response = self.client.get(url)
                self.assertNotContains(response, 'id="comments"')
                self.assertNotContains(response, 'Commento nascosto')
                self.assertEqual(self.client.post(url, {'comment_form': '', 'content': 'x'}).status_code, 403)
        self.assertEqual(event.comments.count(), 1)

    def test_managers_turn_comments_on_from_the_data_form(self):
        event = self.data.open_day
        self.login('manager')
        url = reverse('event-manage-data', args=[event.slug])
        form = self.client.get(url).context['form']
        self.assertIn('comments_enabled', form.fields)
        self.assertContains(self.client.get(url), 'name="comments_enabled"')

    def test_proposed_draft_preview_has_no_comments(self):
        draft = self.data.draft_event  # proposed by the Member
        draft.comments_enabled = True
        draft.save(update_fields=['comments_enabled'])
        url = reverse('event_detail', args=[draft.slug])
        self.login('member')
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'id="comments"')
        self.assertEqual(self.client.post(url, {'comment_form': '', 'content': 'x'}).status_code, 403)
        self.login('manager')
        self.assertContains(self.client.get(url), 'name="comment_form"')

    def test_a_comment_is_on_a_table_or_an_event(self):
        table = self.event.tables.first()
        with self.assertRaises(IntegrityError), transaction.atomic():
            Comment.objects.create(event=self.event, table=table, author=self.data.player, content='x')
