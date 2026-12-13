from django.test import TestCase
from django.urls import reverse

from webapp.models import Comment, CommentType
from webapp.services.ui_personas import seed_ui_personas

BIN = 'aria-label="Elimina commento"'


class CommentModerationTest(TestCase):
    """A comment is deleted by its author and by who moderates the page it is on: on an event its
    managers, on a table its author and the managers of its location or event; superusers anywhere.
    The system comments (who joined or left a table) stay."""

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()
        cls.event = cls.data.event  # Evento Demo, comments on: run by the Manager's shop
        cls.members_table = cls.data.tables['members']  # by the Member, at the Circolo the Manager created
        cls.event_table = cls.data.tables['event']  # by the Manager, in the Evento Demo

    def login(self, persona):
        self.client.logout()
        if persona:
            self.client.force_login(self.data.profile(persona).user)

    def delete(self, comment):
        return self.client.post(reverse('comment-delete', args=[comment.uuid]))

    def comment(self, author='player', **page):
        return Comment.objects.create(author=self.data.profile(author), content='Spam', **page)

    def assert_deletes(self, persona, comment, page_url):
        self.login(persona)
        self.assertContains(self.client.get(page_url), BIN)
        self.assertRedirects(self.delete(comment), page_url)
        self.assertFalse(Comment.objects.filter(pk=comment.pk).exists())

    def assert_cannot_delete(self, persona, comment, page_url):
        self.login(persona)
        self.assertNotContains(self.client.get(page_url), BIN)
        self.assertEqual(self.delete(comment).status_code, 403)
        self.assertTrue(Comment.objects.filter(pk=comment.pk).exists())

    # ── Event page ────────────────────────────────────────────────────────────

    def test_event_managers_and_admin_delete_others_comments(self):
        url = reverse('event_detail', args=[self.event.slug])
        self.event.organizer_location.managers.add(self.data.member)  # a manager who did not create it
        for persona in ('manager', 'member', 'admin'):
            with self.subTest(persona=persona):
                self.assert_deletes(persona, self.comment(event=self.event), url)

    def test_event_others_cannot_delete_others_comments(self):
        url = reverse('event_detail', args=[self.event.slug])
        self.event.participants.create(user_profile=self.data.newcomer)  # attends, may comment
        comment = self.comment(event=self.event)
        for persona in ('newcomer', 'member', 'organizer'):
            with self.subTest(persona=persona):
                self.assert_cannot_delete(persona, comment, url)

    def test_author_deletes_own_comment(self):
        url = reverse('event_detail', args=[self.event.slug])
        self.assert_deletes('player', self.comment(event=self.event), url)

    # ── Table page ────────────────────────────────────────────────────────────

    def test_table_author_and_location_managers_delete_others_comments(self):
        url = reverse('table-detail', args=[self.members_table.slug])
        for persona in ('member', 'manager', 'admin'):
            with self.subTest(persona=persona):
                self.assert_deletes(persona, self.comment(author='newcomer', table=self.members_table), url)

    def test_table_others_cannot_delete_others_comments(self):
        url = reverse('table-detail', args=[self.data.tables['upcoming'].slug])
        comment = self.comment(author='manager', table=self.data.tables['upcoming'])
        self.assert_cannot_delete('player', comment, url)  # a player at the table

    def test_event_table_managed_through_the_event(self):
        url = self.event_table.get_absolute_url()
        self.event.organizer_location.managers.add(self.data.member)  # not the table's author
        self.assert_deletes('member', self.comment(table=self.event_table), url)
        self.event.organizer_location.managers.remove(self.data.member)
        self.assert_cannot_delete('member', self.comment(table=self.event_table), url)

    # ── What nobody does ──────────────────────────────────────────────────────

    def test_system_comments_stay(self):
        comment = Comment.objects.create(
            table=self.members_table, content='PLAYER_IN:demo', comment_type=CommentType.SYSTEM)
        for persona in ('manager', 'admin'):
            with self.subTest(persona=persona):
                self.login(persona)
                self.assertEqual(self.delete(comment).status_code, 403)
        self.assertTrue(Comment.objects.filter(pk=comment.pk).exists())

    def test_visitor_goes_to_login(self):
        comment = self.comment(event=self.event)
        response = self.delete(comment)
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse('login'), response.url)
        self.assertTrue(Comment.objects.filter(pk=comment.pk).exists())

    def test_get_is_not_allowed(self):
        comment = self.comment(event=self.event)
        self.login('player')
        self.assertEqual(self.client.get(reverse('comment-delete', args=[comment.uuid])).status_code, 405)
        self.assertTrue(Comment.objects.filter(pk=comment.pk).exists())
