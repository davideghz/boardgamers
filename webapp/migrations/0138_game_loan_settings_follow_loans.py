from django.db import migrations

# The members' own loans and the borrower's nickname only work with the loans on: off where the
# loans are. The loans of a location without membership requests stay as they are, to be turned
# off from the library's settings.


def turn_off_without_loans(apps, schema_editor):
    Location = apps.get_model('webapp', 'Location')
    Location.objects.filter(enable_game_loans=False, enable_member_game_loans=True).update(
        enable_member_game_loans=False)
    Location.objects.filter(enable_game_loans=False, show_game_loan_borrower=True).update(
        show_game_loan_borrower=False)


class Migration(migrations.Migration):

    dependencies = [
        ('webapp', '0137_seed_events_guides_faq'),
    ]

    operations = [
        migrations.RunPython(turn_off_without_loans, migrations.RunPython.noop),
    ]
