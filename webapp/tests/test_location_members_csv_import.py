from datetime import date
from unittest import mock

from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import translation

from webapp.factories import LocationFactory, UserProfileFactory
from webapp.models import LocationFollower, Member, Membership, Notification
from webapp.services import members_csv
from webapp.services.ui_personas import PERSONAS, seed_ui_personas


class LocationMembersCSVImportTest(TestCase):
    def setUp(self):
        translation.activate('it')
        self.addCleanup(translation.deactivate)
        self.manager = UserProfileFactory(preferred_language='it', is_email_verified=True)
        self.location = LocationFactory(creator=self.manager, enable_membership=True)
        self.client.force_login(self.manager.user)

    def url(self, name, location=None):
        return reverse(name, kwargs={'slug': (location or self.location).slug})

    def upload(self, content, location=None):
        if isinstance(content, str):
            content = content.encode('utf-8')
        return self.client.post(self.url('location-members-csv-import', location), {
            'csv_file': SimpleUploadedFile('members.csv', content, content_type='text/csv'),
        })

    def confirm(self, preview_response, *, link_rows=None, location=None, **extra):
        payload = preview_response.context['confirm_form'].initial['import_payload']
        if link_rows is None:
            link_rows = [
                str(row['index'])
                for row in preview_response.context['preview']['rows']
                if row.get('proposed_link')
            ]
        data = {'import_payload': payload, 'link_rows': link_rows, **extra}
        return self.client.post(self.url('location-members-csv-import-confirm', location), data)

    def test_round_trip_from_italian_export_links_account_and_is_silent(self):
        source = LocationFactory(creator=self.manager, enable_membership=True)
        linked_user = UserProfileFactory(nickname='mario_rossi', is_email_verified=True)
        linked_user.user.email = 'mario@example.com'
        linked_user.user.save(update_fields=['email'])
        src_member = Member.objects.create(
            location=source,
            user_profile=linked_user,
            first_name='Mario',
            last_name='Rossi',
            fiscal_code='RSSMRA85M01H501Z',
            id_document_number='CA12345AA',
            email='mario@example.com',
            phone_number='+393331234567',
            birth_date=date(1985, 8, 1),
            birth_place='Roma',
            nationality='Italiana',
            address='Via Roma 1',
            zip_code='00100',
            city='Roma',
            province='RM',
        )
        Membership.objects.create(
            member=src_member,
            status=Membership.ACTIVE,
            start_date=date(2026, 1, 1),
            end_date=date(2026, 12, 31),
            signed_document=True,
            approved_by=self.manager,
        )

        # Transfer page links import, template and export
        transfer = self.client.get(self.url('location-manage-members-transfer'))
        self.assertEqual(transfer.status_code, 200)
        self.assertContains(transfer, self.url('location-members-csv-import'))
        self.assertContains(transfer, self.url('location-members-csv-template'))
        self.assertContains(transfer, self.url('location-members-csv'))

        # Export from source in Italian and upload to destination
        export = self.client.get(self.url('location-members-csv', source))
        self.assertEqual(export.status_code, 200)
        self.assertTrue(export.content.startswith(b'\xef\xbb\xbf'))

        preview = self.upload(export.content)
        self.assertEqual(preview.status_code, 200)
        p = preview.context['preview']
        self.assertEqual(p['new_count'], 1)
        self.assertEqual(p['error_count'], 0)
        self.assertEqual(p['proposed_links_count'], 1)
        self.assertEqual(p['rows'][0]['proposed_link']['user_profile_id'], linked_user.pk)
        self.assertEqual(p['rows'][0]['proposed_link']['reason'], 'verified_email')
        # Nothing saved before confirm
        self.assertFalse(self.location.members.exists())

        resp = self.confirm(preview)
        self.assertRedirects(resp, self.url('location-manage-members'))

        imported = self.location.members.get(fiscal_code='RSSMRA85M01H501Z')
        self.assertEqual(imported.first_name, 'Mario')
        self.assertEqual(imported.last_name, 'Rossi')
        self.assertEqual(imported.id_document_number, 'CA12345AA')
        self.assertEqual(imported.birth_date, date(1985, 8, 1))
        self.assertEqual(imported.province, 'RM')
        self.assertEqual(imported.user_profile_id, linked_user.pk)

        ms = imported.memberships.get()
        self.assertEqual(ms.status, Membership.ACTIVE)
        self.assertEqual(ms.start_date, date(2026, 1, 1))
        self.assertEqual(ms.end_date, date(2026, 12, 31))
        self.assertTrue(ms.signed_document)
        self.assertEqual(ms.approved_by_id, self.manager.pk)

        # Silent import: no emails, no notifications, no silent auto-follow
        self.assertEqual(len(mail.outbox), 0)
        self.assertFalse(Notification.objects.exists())
        self.assertFalse(LocationFollower.objects.filter(location=self.location, user_profile=linked_user).exists())

        # Re-importing the exact same export updates the member without duplicating Membership
        preview2 = self.upload(export.content)
        self.assertEqual(preview2.context['preview']['update_count'], 1)
        self.assertEqual(preview2.context['preview']['proposed_links_count'], 0)
        self.confirm(preview2)
        self.assertEqual(self.location.members.count(), 1)
        self.assertEqual(imported.memberships.count(), 1)

    def test_semicolon_csv_italian_dates_and_historical_expired_membership(self):
        csv_text = (
            "Nome;Cognome;CF;Data di nascita;Stato adesione;Data inizio;Data fine;Documento firmato;Colonna Extra\n"
            "Giulia;Bianchi;;15/03/1992 00:00;Scaduta;09/01/2024 00:00;31/12/2024 23:59:59;Sì;foo\n"
            "Luca;Verdi;;20-11-1990 00:00:00;;;;;bar\n"
            "Elena;Neri;;1995-04-02T00:00:00Z;Attiva;01.01.2026;31.12.2026;No;baz\n"
        )
        preview = self.upload(csv_text)
        p = preview.context['preview']
        self.assertEqual(p['new_count'], 3)
        self.assertEqual(p['error_count'], 0)
        self.assertEqual(p['rows_without_membership_count'], 1)
        # Recognized and ignored columns are both exposed in preview
        self.assertEqual(p['ignored_columns'], ['Colonna Extra'])
        recognized_by_field = {col['field']: col for col in p['recognized_columns']}
        self.assertEqual(recognized_by_field['fiscal_code']['header'], 'CF')
        self.assertFalse(recognized_by_field['fiscal_code']['same_label'])
        self.assertContains(preview, 'CF → Codice fiscale')
        self.assertContains(preview, 'Colonna Extra')

        # Apply default active membership only to rows without dates/status
        resp = self.confirm(
            preview,
            default_membership_enabled='on',
            default_start_date='2026-09-01',
            default_end_date='2027-08-31',
            default_signed_document='on',
        )
        self.assertRedirects(resp, self.url('location-manage-members'))

        giulia = self.location.members.get(last_name='Bianchi')
        self.assertEqual(giulia.birth_date, date(1992, 3, 15))
        g_ms = giulia.memberships.get()
        self.assertEqual(g_ms.status, Membership.EXPIRED)
        self.assertEqual(g_ms.start_date, date(2024, 1, 9))
        self.assertEqual(g_ms.end_date, date(2024, 12, 31))
        self.assertTrue(g_ms.signed_document)

        luca = self.location.members.get(last_name='Verdi')
        self.assertEqual(luca.birth_date, date(1990, 11, 20))
        l_ms = luca.memberships.get()
        self.assertEqual(l_ms.status, Membership.ACTIVE)
        self.assertEqual(l_ms.start_date, date(2026, 9, 1))
        self.assertEqual(l_ms.end_date, date(2027, 8, 31))
        self.assertTrue(l_ms.signed_document)

        elena = self.location.members.get(last_name='Neri')
        self.assertEqual(elena.birth_date, date(1995, 4, 2))
        e_ms = elena.memberships.get()
        self.assertEqual(e_ms.status, Membership.ACTIVE)
        self.assertEqual(e_ms.start_date, date(2026, 1, 1))
        self.assertEqual(e_ms.end_date, date(2026, 12, 31))
        self.assertFalse(e_ms.signed_document)

    def test_matching_order_non_empty_update_and_family_shared_email(self):
        # Existing member matched by fiscal code: preserve existing phone/city when CSV leaves them empty
        existing = Member.objects.create(
            location=self.location,
            first_name='Anna',
            last_name='Neri',
            fiscal_code='NRENNA90A41F205X',
            email='anna@example.com',
            phone_number='+393339999999',
            city='Milano',
        )
        # Existing member matched by name + birth date
        by_identity = Member.objects.create(
            location=self.location,
            first_name='Paolo',
            last_name='Gialli',
            birth_date=date(1988, 5, 10),
            city='Torino',
        )

        # Two family members sharing the same email but with distinct fiscal codes -> NOT duplicates
        csv_text = (
            "First Name,Last Name,Fiscal Code,Email,Phone,Date of Birth,City\n"
            "Anna,Neri,nrenna90a41f205x,anna.new@example.com,,,\n"
            "Paolo,Gialli,,,+393401112233,1988-05-10,\n"
            "Marco,Parenti,PRNMRC10A01F205K,family@example.com,,,\n"
            "Sara,Parenti,PRNSRA12B42F205W,family@example.com,,,\n"
            "Marco,Parenti,PRNMRC10A01F205K,family@example.com,,,\n"  # duplicate of line 4
        )
        preview = self.upload(csv_text)
        p = preview.context['preview']
        self.assertEqual(p['update_count'], 2)
        self.assertEqual(p['new_count'], 2)
        self.assertEqual(p['duplicate_count'], 1)
        self.assertEqual(p['error_count'], 0)
        self.assertEqual(p['rows'][4]['outcome'], 'duplicate')
        self.assertEqual(p['rows'][4]['duplicate_of_line'], 4)
        self.assertEqual(p['rows'][4]['duplicate_reason'], 'fiscal_code')
        self.assertEqual(p['rows'][2]['duplicate_lines'], [6])
        self.assertContains(preview, 'verrà importata')
        self.assertContains(preview, 'Saltata: stesso codice fiscale della riga #4')

        self.confirm(preview)

        existing.refresh_from_db()
        self.assertEqual(existing.email, 'anna.new@example.com')
        self.assertEqual(str(existing.phone_number), '+393339999999')
        self.assertEqual(existing.city, 'Milano')

        by_identity.refresh_from_db()
        self.assertEqual(str(by_identity.phone_number), '+393401112233')
        self.assertEqual(by_identity.city, 'Torino')

        self.assertEqual(self.location.members.filter(email='family@example.com').count(), 2)

    def test_phase_3a_account_link_rules_and_manager_opt_out(self):
        verified = UserProfileFactory(nickname='verified_nick', is_email_verified=True)
        verified.user.email = 'verified@example.com'
        verified.user.save(update_fields=['email'])

        unverified = UserProfileFactory(nickname='unverified_nick', is_email_verified=False)
        unverified.user.email = 'unverified@example.com'
        unverified.user.save(update_fields=['email'])

        by_username = UserProfileFactory(nickname='solo_nick', is_email_verified=False)
        already_member_profile = UserProfileFactory(nickname='already_here', is_email_verified=True)
        already_member_profile.user.email = 'already@example.com'
        already_member_profile.user.save(update_fields=['email'])
        Member.objects.create(
            location=self.location,
            user_profile=already_member_profile,
            first_name='Esistente',
            last_name='Socio',
            fiscal_code='SCISST80A01H501A',
        )

        csv_text = (
            "Nome,Cognome,Codice Fiscale,Email,Username\n"
            "Uno,Verificato,,verified@example.com,\n"
            "Due,NonVerificato,,unverified@example.com,\n"
            "Tre,PerUsername,,altro@example.com,solo_nick\n"
            "Quattro,GiaCollegato,GCLQTT82B02H501B,already@example.com,\n"
        )
        preview = self.upload(csv_text)
        rows = preview.context['preview']['rows']
        self.assertEqual(rows[0]['proposed_link']['user_profile_id'], verified.pk)
        self.assertEqual(rows[0]['proposed_link']['reason'], 'verified_email')
        # Unverified email must NEVER be proposed
        self.assertIsNone(rows[1]['proposed_link'])
        # Username match works even if email differs
        self.assertEqual(rows[2]['proposed_link']['user_profile_id'], by_username.pk)
        self.assertEqual(rows[2]['proposed_link']['reason'], 'username')
        # Only the verified email starts ticked: a username match is the manager's call
        self.assertEqual(preview.context['checked_link_rows'], {0})
        # User already linked to another member in this location must NOT be proposed
        self.assertIsNone(rows[3]['proposed_link'])

        # Manager unchecks row 2 (keeps only row 0 checked)
        self.confirm(preview, link_rows=['0'])
        self.assertEqual(self.location.members.get(first_name='Uno').user_profile_id, verified.pk)
        self.assertIsNone(self.location.members.get(first_name='Due').user_profile_id)
        self.assertIsNone(self.location.members.get(first_name='Tre').user_profile_id)
        self.assertIsNone(self.location.members.get(first_name='Quattro').user_profile_id)

    def test_validation_errors_and_ambiguous_match_are_reported_and_skipped(self):
        # Two existing members with the same email -> ambiguous match
        Member.objects.create(location=self.location, first_name='A', last_name='Dup', email='dup@example.com')
        Member.objects.create(location=self.location, first_name='B', last_name='Dup', email='dup@example.com')

        csv_text = (
            "Nome,Cognome,Codice Fiscale,Email,Telefono,Provincia,Stato adesione,Data inizio,Data fine\n"
            "Valido,Socio,,,,,,,\n"
            ",SenzaNome,,,,,,,\n"
            "CF,Errato,12345,not-an-email,000,ROMA,Attiva,2026-12-31,2026-01-01\n"
            "Ambiguo,Match,,dup@example.com,,,,,\n"
            "Attivo,SenzaDate,,,,,Attiva,,\n"
        )
        preview = self.upload(csv_text)
        p = preview.context['preview']
        self.assertEqual(p['new_count'], 1)
        self.assertEqual(p['error_count'], 4)
        self.assertEqual(p['rows'][0]['outcome'], 'new')
        self.assertEqual(p['rows'][1]['outcome'], 'error')
        self.assertEqual(p['rows'][2]['outcome'], 'error')
        self.assertEqual(p['rows'][3]['outcome'], 'error')
        self.assertEqual(p['rows'][4]['outcome'], 'error')

        self.confirm(preview)
        self.assertTrue(self.location.members.filter(first_name='Valido', last_name='Socio').exists())
        self.assertEqual(self.location.members.count(), 3)  # 2 existing + 1 valid

    def test_file_level_errors_and_row_limit(self):
        # Missing required headers
        resp = self.upload("Email,Telefono\na@b.it,+393331234567\n")
        self.assertEqual(resp.status_code, 200)
        self.assertIsNone(resp.context['preview'])
        self.assertTrue(resp.context['upload_form'].errors)

        # Non-UTF-8 bytes
        resp_bin = self.upload(b'\xff\xfeinvalid')
        self.assertEqual(resp_bin.status_code, 200)
        self.assertTrue(resp_bin.context['upload_form'].errors)

        # Over MAX_CSV_RECORDS
        with mock.patch.object(members_csv, 'MAX_CSV_RECORDS', 2):
            resp_limit = self.upload("Nome,Cognome\nA,B\nC,D\nE,F\n")
        self.assertEqual(resp_limit.status_code, 200)
        self.assertTrue(resp_limit.context['upload_form'].errors)

    def test_confirm_validation_preserves_preview_and_rejects_expired_or_foreign_token(self):
        preview = self.upload("Nome,Cognome\nMario,Rossi\n")
        # Checking default_membership_enabled without dates re-renders preview with errors
        bad_confirm = self.confirm(preview, default_membership_enabled='on')
        self.assertEqual(bad_confirm.status_code, 200)
        self.assertTrue(bad_confirm.context['confirm_form'].errors)
        self.assertIsNotNone(bad_confirm.context['preview'])
        self.assertFalse(self.location.members.exists())

        # Token cannot be used against another location
        other = LocationFactory(creator=self.manager, enable_membership=True)
        wrong_loc = self.confirm(preview, location=other)
        self.assertRedirects(wrong_loc, self.url('location-members-csv-import', other))
        self.assertFalse(other.members.exists())

        # Valid confirm succeeds; the same payload is refused afterwards (double submit)
        ok = self.confirm(preview)
        self.assertRedirects(ok, self.url('location-manage-members'))
        self.assertEqual(self.location.members.count(), 1)

        second = self.confirm(preview)
        self.assertRedirects(second, self.url('location-members-csv-import'))
        self.assertEqual(self.location.members.count(), 1)

    def test_the_preview_is_not_kept_on_our_side(self):
        preview = self.upload("Nome,Cognome,Codice Fiscale\nMario,Rossi,RSSMRA85M01H501Z\n")
        self.assertFalse(any('members' in key for key in self.client.session.keys()))
        self.confirm(preview)
        # Only the digest of the applied payload, no personal data
        stored = str(dict(self.client.session))
        self.assertNotIn('Rossi', stored)
        self.assertNotIn('RSSMRA', stored)

    def test_confirm_rejects_an_expired_payload_or_another_manager(self):
        preview = self.upload("Nome,Cognome\nMario,Rossi\n")
        with mock.patch.object(members_csv, 'IMPORT_PAYLOAD_MAX_AGE', -1):
            expired = self.confirm(preview)
        self.assertRedirects(expired, self.url('location-members-csv-import'))

        colleague = UserProfileFactory(is_email_verified=True)
        self.location.managers.add(colleague)
        self.client.force_login(colleague.user)
        foreign = self.confirm(preview)
        self.assertRedirects(foreign, self.url('location-members-csv-import'))

        tampered = self.client.post(self.url('location-members-csv-import-confirm'),
                                    {'import_payload': 'not-a-signed-payload'})
        self.assertRedirects(tampered, self.url('location-members-csv-import'))
        self.assertFalse(self.location.members.exists())

    def test_confirm_shows_the_preview_again_when_the_members_changed(self):
        preview = self.upload("Nome,Cognome,Email\nMario,Rossi,mario@example.com\n")
        self.assertEqual(preview.context['preview']['new_count'], 1)
        # Meanwhile another manager adds him by hand
        added = Member.objects.create(location=self.location, first_name='Mario', last_name='Rossi',
                                      email='mario@example.com')

        changed = self.confirm(preview)
        self.assertEqual(changed.status_code, 200)
        self.assertEqual(changed.context['preview']['update_count'], 1)
        self.assertEqual(self.location.members.count(), 1)

        # Confirming the preview shown again applies it
        self.assertRedirects(self.confirm(changed), self.url('location-manage-members'))
        self.assertEqual(self.location.members.get(), added)

    def test_nickname_and_stato_columns_are_not_read(self):
        UserProfileFactory(nickname='solo_nick')
        preview = self.upload("Nome,Cognome,Nickname,Stato\nMario,Rossi,solo_nick,Italia\n")
        p = preview.context['preview']
        self.assertEqual(p['ignored_columns'], ['Nickname', 'Stato'])
        self.assertEqual(p['error_count'], 0)
        self.assertIsNone(p['rows'][0]['proposed_link'])

    def test_only_active_or_expired_memberships_are_imported(self):
        preview = self.upload(
            "Nome,Cognome,Stato adesione,Data inizio,Data fine\n"
            "Anna,Attesa,In attesa,2026-01-01,2026-12-31\n"
            "Bruno,Rifiuto,Rifiutata,,\n"
            "Carla,Storico,Scaduta,2024-01-01,2024-12-31\n"
        )
        rows = preview.context['preview']['rows']
        self.assertEqual([row['outcome'] for row in rows], ['error', 'error', 'new'])
        self.assertIn('Sono importabili solo', rows[0]['errors'][0])

    def test_template_download_reimports_cleanly(self):
        tmpl = self.client.get(self.url('location-members-csv-template'))
        self.assertEqual(tmpl.status_code, 200)
        self.assertTrue(tmpl.content.startswith(b'\xef\xbb\xbf'))
        preview = self.upload(tmpl.content)
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview.context['preview']['total'], 0)

    def test_google_active_member_with_blank_or_different_member_email_is_updated_not_duplicated(self):
        google_profile = UserProfileFactory(nickname='mario_google', is_email_verified=True)
        google_profile.user.email = 'mario.google@gmail.com'
        google_profile.user.save(update_fields=['email'])
        existing_google = Member.objects.create(
            location=self.location,
            user_profile=google_profile,
            first_name='Mario',
            last_name='Rossi',
            email='',  # blank Member.email, e.g. added via UserPickerWidget
        )
        Membership.objects.create(
            member=existing_google,
            status=Membership.ACTIVE,
            start_date=date(2026, 1, 1),
            end_date=date(2026, 12, 31),
            approved_by=self.manager,
        )

        username_profile = UserProfileFactory(nickname='luca_g', is_email_verified=True)
        username_profile.user.email = 'luca.private@gmail.com'
        username_profile.user.save(update_fields=['email'])
        existing_by_nick = Member.objects.create(
            location=self.location,
            user_profile=username_profile,
            first_name='Luca',
            last_name='Bianchi',
            email='luca.old@example.com',
        )

        csv_text = (
            "Nome,Cognome,Email,Username,Città,Stato adesione,Data inizio,Data fine\n"
            "Mario,Rossi,mario.google@gmail.com,,Bologna,Attiva,2026-01-01,2026-12-31\n"
            "Luca,Bianchi,luca.club@example.com,luca_g,Firenze,,,\n"
        )
        preview = self.upload(csv_text)
        p = preview.context['preview']
        self.assertEqual(p['new_count'], 0)
        self.assertEqual(p['update_count'], 2)
        self.assertEqual(p['possible_duplicate_count'], 0)
        self.assertEqual(p['rows'][0]['match_reason'], 'account_email')
        self.assertEqual(p['rows'][0]['matched_member_id'], existing_google.pk)
        self.assertEqual(p['rows'][1]['match_reason'], 'account_username')
        self.assertEqual(p['rows'][1]['matched_member_id'], existing_by_nick.pk)

        self.confirm(preview)
        self.assertEqual(self.location.members.count(), 2)
        existing_google.refresh_from_db()
        self.assertEqual(existing_google.email, 'mario.google@gmail.com')
        self.assertEqual(existing_google.city, 'Bologna')
        self.assertEqual(existing_google.memberships.count(), 1)
        existing_by_nick.refresh_from_db()
        self.assertEqual(existing_by_nick.city, 'Firenze')

    def test_username_of_a_member_with_another_name_is_left_to_the_manager(self):
        profile = UserProfileFactory(nickname='marco')
        member = Member.objects.create(
            location=self.location, user_profile=profile, first_name='Marco', last_name='Blu', email='marco@example.com')

        preview = self.upload("Nome,Cognome,Email,Username\nGiulia,Verdi,giulia@example.com,marco\n")
        row = preview.context['preview']['rows'][0]
        self.assertEqual(row['outcome'], 'possible_duplicate')
        self.assertEqual([cand['member_id'] for cand in row['possible_duplicates']], [member.pk])
        self.assertContains(preview, 'Stesso username di un socio')

        self.confirm(preview)
        member.refresh_from_db()
        self.assertEqual((member.full_name, member.email), ('Marco Blu', 'marco@example.com'))

    def test_a_possible_duplicate_does_not_discard_the_rows_after_it(self):
        Member.objects.create(location=self.location, first_name='Mario', last_name='Rossi', email='a@example.com')

        preview = self.upload(
            "Nome,Cognome,Codice Fiscale,Email\n"
            "Mario,Rossi,RSSMRA85M01H501Z,b@example.com\n"
            "Mario,Rossi,RSSMRA85M01H501Z,b@example.com\n"
            "Marta,Neri,,b@example.com\n"
        )
        rows = preview.context['preview']['rows']
        self.assertEqual([row['outcome'] for row in rows], ['possible_duplicate', 'possible_duplicate', 'new'])
        self.assertEqual(rows[0]['duplicate_lines'], [])

        # The same fiscal code chosen twice is still created once
        self.confirm(preview, possible_dup_0='create', possible_dup_1='create')
        self.assertTrue(self.location.members.filter(first_name='Marta', last_name='Neri').exists())
        self.assertEqual(self.location.members.filter(fiscal_code='RSSMRA85M01H501Z').count(), 1)

    def test_possible_duplicates_same_name_different_email_support_skip_update_and_create(self):
        google_profile = UserProfileFactory(nickname='chiara_g', is_email_verified=True)
        google_profile.user.email = 'chiara@gmail.com'
        google_profile.user.save(update_fields=['email'])
        existing_chiara = Member.objects.create(
            location=self.location,
            user_profile=google_profile,
            first_name='Chiara',
            last_name='Verdi',
            email='chiara@gmail.com',
        )
        existing_paolo = Member.objects.create(
            location=self.location,
            first_name='Paolo',
            last_name='Neri',
            email='paolo.one@example.com',
        )
        existing_elena = Member.objects.create(
            location=self.location,
            first_name='Elena',
            last_name='Gialli',
            email='elena.one@example.com',
            birth_date=date(1990, 1, 1),
        )

        csv_text = (
            "Nome,Cognome,Email,Data di nascita,Città\n"
            "Chiara,Verdi,chiara@azienda.it,,Milano\n"         # row 0: possible dup of existing_chiara -> manager chooses update
            "Paolo,Neri,paolo.two@example.com,,Roma\n"          # row 1: possible dup of existing_paolo -> default skip
            "Paolo,Neri,paolo.three@example.com,,Torino\n"      # row 2: possible dup of existing_paolo + line 3 -> manager chooses create
            "Elena,Gialli,elena.two@example.com,1995-06-15,\n"  # row 3: different birth date -> NOT a duplicate, new!
        )
        preview = self.upload(csv_text)
        p = preview.context['preview']
        self.assertEqual(p['possible_duplicate_count'], 3)
        self.assertEqual(p['new_count'], 1)
        self.assertEqual(p['rows'][0]['outcome'], 'possible_duplicate')
        self.assertEqual(p['rows'][0]['possible_duplicates'][0]['member_id'], existing_chiara.pk)
        self.assertEqual(p['rows'][1]['outcome'], 'possible_duplicate')
        self.assertEqual(p['rows'][2]['outcome'], 'possible_duplicate')
        self.assertEqual(p['rows'][2]['possible_duplicate_lines'][0]['line'], 3)
        self.assertEqual(p['rows'][3]['outcome'], 'new')

        resp = self.confirm(
            preview,
            **{
                'possible_dup_0': f'update:{existing_chiara.pk}',
                'possible_dup_1': 'skip',
                'possible_dup_2': 'create',
            },
        )
        self.assertRedirects(resp, self.url('location-manage-members'))

        existing_chiara.refresh_from_db()
        self.assertEqual(existing_chiara.city, 'Milano')
        # Paolo had 1 existing + row 1 skipped + row 2 created -> 2 total
        self.assertEqual(self.location.members.filter(first_name='Paolo', last_name='Neri').count(), 2)
        self.assertFalse(self.location.members.filter(email='paolo.two@example.com').exists())
        self.assertTrue(self.location.members.filter(email='paolo.three@example.com').exists())
        # Elena had different birth date -> imported as new
        self.assertEqual(self.location.members.filter(first_name='Elena', last_name='Gialli').count(), 2)


class LocationMembersCSVImportPermissionsTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.data = seed_ui_personas()

    def test_only_location_managers_can_access_member_import_endpoints(self):
        slug = self.data.circolo.slug
        get_urls = [
            reverse('location-manage-members-transfer', kwargs={'slug': slug}),
            reverse('location-members-csv-template', kwargs={'slug': slug}),
            reverse('location-members-csv-import', kwargs={'slug': slug}),
        ]
        confirm_url = reverse('location-members-csv-import-confirm', kwargs={'slug': slug})

        # Anonymous -> redirected to login
        for url in (*get_urls, confirm_url):
            resp = self.client.get(url) if url in get_urls else self.client.post(url)
            self.assertEqual(resp.status_code, 302)
            self.assertIn(reverse('login'), resp['Location'])

        # Non-manager personas -> 403
        for persona in PERSONAS:
            if persona == 'manager':
                continue
            self.client.force_login(self.data.profile(persona).user)
            for url in get_urls:
                with self.subTest(persona=persona, url=url):
                    self.assertEqual(self.client.get(url).status_code, 403)
            with self.subTest(persona=persona, url=confirm_url):
                self.assertEqual(self.client.post(confirm_url).status_code, 403)

        # Manager -> 200
        self.client.force_login(self.data.profile('manager').user)
        for url in get_urls:
            with self.subTest(persona='manager', url=url):
                self.assertEqual(self.client.get(url).status_code, 200)
