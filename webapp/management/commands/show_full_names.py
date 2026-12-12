from django.core.management.base import BaseCommand

from webapp.models import UserProfile


class Command(BaseCommand):
    help = 'Turn on "Show first and last name" (UserProfile.show_full_name) for every user who has it off'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='Count the users without saving')

    def handle(self, *args, **kwargs):
        profiles = UserProfile.objects.filter(show_full_name=False)
        if kwargs['dry_run']:
            self.stdout.write(f"{profiles.count()} user(s) would show their first and last name.")
            return
        updated = profiles.update(show_full_name=True)
        self.stdout.write(self.style.SUCCESS(f"{updated} user(s) now show their first and last name."))
