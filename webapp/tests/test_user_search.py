from django.test import TestCase, Client
from django.urls import reverse

from webapp.factories import LocationFactory, UserProfileFactory
from webapp.forms import LocationPickerWidget, UserPickerWidget
from webapp.models import FavoriteUser


class UserSearchFavoriteTest(TestCase):
    """The user picker's search flags the viewer's favorites with `is_favorite`."""

    def setUp(self):
        self.viewer = UserProfileFactory(nickname='viewer')
        self.other = UserProfileFactory(nickname='other')
        self.exact = UserProfileFactory(nickname='dado')
        self.favorite = UserProfileFactory(nickname='zdado')
        self.plain = UserProfileFactory(nickname='dadone')
        FavoriteUser.objects.create(owner=self.viewer, favorite=self.favorite)
        # Someone else's favorite is not the viewer's
        FavoriteUser.objects.create(owner=self.other, favorite=self.plain)
        self.client = Client()
        self.client.force_login(self.viewer.user)
        self.url = reverse('user-search')

    def test_search_flags_only_the_viewers_favorites(self):
        results = self.client.get(self.url, {'q': 'dado'}).json()['results']
        self.assertEqual([(r['title'], r['is_favorite']) for r in results], [
            ('dado', False), ('zdado', True), ('dadone', False)])

    def test_quick_picks_are_all_favorites(self):
        results = self.client.get(self.url, {'favorites': '1'}).json()['results']
        self.assertEqual([(r['title'], r['is_favorite']) for r in results], [('zdado', True)])


class SearchPickerFavoriteStarTest(TestCase):
    """Only the user picker carries the favorite star."""

    def test_user_picker_has_the_star(self):
        html = UserPickerWidget().render('player', None)
        self.assertIn('data-picker-favorite', html)
        self.assertIn('data-picker-favorite-icon', html)

    def test_location_picker_has_no_star(self):
        html = LocationPickerWidget().render('location', None)
        self.assertNotIn('data-picker-favorite', html)


class TeamFavoriteStarTest(TestCase):
    """The star beside a favorite's name also shows in partials included with `only` (the team list)."""

    def test_team_list_stars_the_owners_favorite_manager(self):
        owner = UserProfileFactory(nickname='owner')
        favorite = UserProfileFactory(nickname='favorite')
        plain = UserProfileFactory(nickname='plain')
        location = LocationFactory(creator=owner)
        location.managers.add(favorite, plain)
        FavoriteUser.objects.create(owner=owner, favorite=favorite)
        self.client.force_login(owner.user)
        html = self.client.get(reverse('location-manage-managers', args=[location.slug])).content.decode()
        star = ' <span class="inline-flex align-text-bottom text-warning">'
        self.assertIn('favorite' + star, html)
        self.assertIn('plain</span>', html)
