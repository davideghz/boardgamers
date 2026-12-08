import datetime

from django.test import TestCase
from django.urls import reverse

from webapp.factories import GameFactory, LocationFactory, UserProfileFactory
from webapp.models import Table


class EmptySlugTest(TestCase):
    """A title of only emoji slugified to '', saved an empty slug and broke reverse('table-detail')."""

    def make_table(self, title):
        return Table.objects.create(
            title=title, author=UserProfileFactory(), location=LocationFactory(),
            date=datetime.date(2026, 11, 10), time=datetime.time(20, 30),
        )

    def test_emoji_title_gets_fallback_slug(self):
        first = self.make_table('🎲🎲')
        second = self.make_table('🎲')
        self.assertEqual(first.slug, 'table')
        self.assertTrue(second.slug.startswith('table-'))
        reverse('table-detail', kwargs={'slug': first.slug})

    def test_existing_empty_slug_is_regenerated_on_save(self):
        table = self.make_table('🎲')
        Table.objects.filter(pk=table.pk).update(slug='')
        table.refresh_from_db()
        table.save()
        self.assertEqual(table.slug, 'table')


class UntitledTableSlugTest(TestCase):
    """A table without a title takes its slug from its game: saving it again kept comparing the
    empty title with the game's name, so the slug changed on every save, links included."""

    def make_table(self, game, title=''):
        return Table.objects.create(
            title=title, game=game, author=UserProfileFactory(), location=LocationFactory(),
            date=datetime.date(2026, 11, 10), time=datetime.time(20, 30),
        )

    def test_saving_again_keeps_the_slug(self):
        game = GameFactory(name='Catan')
        self.make_table(game)
        table = self.make_table(game)  # 'catan' is taken: it gets a random suffix
        slug = table.slug
        self.assertTrue(slug.startswith('catan-'))

        table.description = 'Si gioca'
        table.save()
        Table.objects.get(pk=table.pk).save()

        table.refresh_from_db()
        self.assertEqual(table.slug, slug)

    def test_a_new_title_or_game_still_renames_it(self):
        catan, carcassonne = GameFactory(name='Catan'), GameFactory(name='Carcassonne')
        table = self.make_table(catan)

        table.game = carcassonne
        table.save()
        self.assertEqual(table.slug, 'carcassonne')

        table.title = 'Torneo di primavera'
        table.save()
        self.assertEqual(table.slug, 'torneo-di-primavera')
