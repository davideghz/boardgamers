from django.db import migrations

# Loans need the membership requests on: off where those are closed. The members' own loans and the
# borrower's nickname follow the loans: off where the loans are.


def turn_off_without_loans(apps, schema_editor):
    Location = apps.get_model('webapp', 'Location')
    Location.objects.filter(enable_membership=False, enable_game_loans=True).update(enable_game_loans=False)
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
