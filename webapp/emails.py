from django.conf import settings
from django.urls import reverse
from django.core.mail import send_mail
from django.template.loader import render_to_string
from django.utils import translation

from webapp import messages
from webapp.models import UserProfile


def send_user_email_verification_code(user_profile, next_url='', code=None):
    """
    Sends an email to the user with both a 6-digit OTP code and a one-click
    verification link for account activation.

    :param user_profile: The UserProfile instance of the user receiving the email.
    :param next_url: The page the link leads back to, if any (already checked to be ours).
    :param code: Optional pre-issued 6-digit OTP code (generated automatically if omitted).
    """
    if not user_profile.user.email:
        return
    if code is None:
        from webapp.services.email_verification import issue_verification_code
        code, _ = issue_verification_code(user_profile, force=True)
    lang = user_profile.preferred_language or settings.LANGUAGE_CODE
    context = {
        'nickname': user_profile.nickname,
        'code': code,
        'button_href': UserProfile.get_activation_link(user_profile.user, next_url),
    }
    with translation.override(lang):
        text_content = render_to_string('emails/email_verification_code.html', context=context)
        html_content = render_to_string('emails/email_verification_code_html.html', context=context)
        subject = str(messages.EMAIL_SUBJECT_VERIFICATION_CODE)
    send_mail(
        subject,
        text_content,
        settings.DEFAULT_FROM_EMAIL,
        [user_profile.user.email],
        html_message=html_content,
    )


def send_email_change_confirmation(user_profile, new_email, link):
    """
    Sends the link that confirms a change of email to the new address.

    :param user_profile: The UserProfile instance of the user changing email.
    :param new_email: The address to confirm.
    :param link: The absolute confirmation URL.
    """
    context = {
        'nickname': user_profile.nickname,
        'button_href': link,
    }
    text_content = render_to_string('emails/email_change_confirmation.html', context=context)
    html_content = render_to_string('emails/email_change_confirmation_html.html', context=context)
    send_mail(
        messages.EMAIL_SUBJECT_VERIFICATION_CODE,
        text_content,
        settings.DEFAULT_FROM_EMAIL,
        [new_email],
        html_message=html_content,
    )


def send_admin_contact_message(cleaned_data):
    """
    Sends an email to the admin with a contact message submitted by a user.

    :param cleaned_data: A dictionary containing the name, email, and message from the contact form.
    """
    context = {
        'name': cleaned_data.get('name'),
        'email': cleaned_data.get('email'),
        'message': cleaned_data.get('message'),
    }
    text_content = render_to_string('emails/email_contacts.html', context=context)
    html_content = render_to_string('emails/email_contacts_html.html', context=context)
    send_mail(
        messages.EMAIL_SUBJECT_CONTACTS,
        text_content,
        settings.DEFAULT_FROM_EMAIL,
        ['davideghz@gmail.com'],
        html_message=html_content,
    )


def send_admin_notification_event_published(item, published_by):
    """
    Sends an email to the admin about an event or a festival its managers just published, so an
    abusive one can be blocked from the admin.

    :param item: The published Event or Festival instance.
    :param published_by: The UserProfile who published it.
    """
    if not settings.ADMIN_PERSONAL_EMAIL:
        return
    creator = getattr(item, 'creator', None)
    context = {
        'is_festival': item._meta.model_name == 'festival',
        'name': item.name,
        'city': item.city,
        'creator': creator.nickname if creator else '',
        'published_by': published_by.nickname,
        'event_href': settings.DOMAIN_URL + item.get_absolute_url(),
        'button_href': settings.DOMAIN_URL + reverse(f'admin:webapp_{item._meta.model_name}_change', args=[item.pk]),
    }
    # The admin reads it in the site's default language, whatever the creator's.
    with translation.override(settings.LANGUAGE_CODE):
        subject_text = (messages.EMAIL_SUBJECT_FESTIVAL_PUBLISHED if context['is_festival']
                        else messages.EMAIL_SUBJECT_EVENT_PUBLISHED)
        subject = f"{subject_text}: {item.name}"
        text_content = render_to_string('emails/email_admin_event_published.html', context=context)
        html_content = render_to_string('emails/email_admin_event_published_html.html', context=context)
    send_mail(
        subject,
        text_content,
        settings.DEFAULT_FROM_EMAIL,
        [settings.ADMIN_PERSONAL_EMAIL],
        html_message=html_content,
    )


def send_notification_new_table(user_profile, new_table):
    if not user_profile.user.email:
        return
    """
    Sends a notification email to the user about a newly created game table.

    :param user_profile: The UserProfile instance of the user receiving the email.
    :param new_table: The new table instance containing details about the new table.
    """
    table_url = settings.DOMAIN_URL + reverse('table-detail', kwargs={'slug': new_table.slug})

    context = {
        'user_profile': user_profile,
        'title': new_table.display_title,
        'game': new_table.game,
        'date': new_table.date,
        'time': new_table.time,
        'location_name': new_table.location.name if new_table.location else "Location non disponibile",
        'button_href': table_url,
    }
    text_content = render_to_string('emails/email_notification_new_table.html', context=context)
    html_content = render_to_string('emails/email_notification_new_table_html.html', context=context)

    send_mail(
        messages.EMAIL_SUBJECT_NOTIFICATION_NEW_TABLE,
        text_content,
        settings.DEFAULT_FROM_EMAIL,
        [user_profile.user.email],
        html_message=html_content,
    )


def send_email_notification_deleted_table(user_profile, deleted_table):
    if not user_profile.user.email:
        return
    """
    Sends a notification email to the user about a deleted game table.

    :param user_profile: The UserProfile instance of the user receiving the email.
    :param new_table: The new table instance containing details about the deleted table.
    """
    if deleted_table.event_id:
        table_url = settings.DOMAIN_URL + reverse('event_detail', kwargs={'slug': deleted_table.event.slug})
        location_name = deleted_table.event.name
    else:
        table_url = settings.DOMAIN_URL + reverse('location-detail', kwargs={'slug': deleted_table.location.slug})
        location_name = deleted_table.location.name

    context = {
        'user_profile': user_profile,
        'title': deleted_table.display_title,
        'game': deleted_table.game,
        'date': deleted_table.date,
        'location_name': location_name,
        'button_href': table_url,
    }
    text_content = render_to_string('emails/email_notification_deleted_table.html', context=context)
    html_content = render_to_string('emails/email_notification_deleted_table_html.html', context=context)

    send_mail(
        messages.EMAIL_SUBJECT_NOTIFICATION_DELETED_TABLE,
        text_content,
        settings.DEFAULT_FROM_EMAIL,
        [user_profile.user.email],
        html_message=html_content,
    )


def send_email_notification_new_player(user_profile, table, new_player):
    if not user_profile.user.email:
        return
    """
    Sends a notification email when a new player joins a table.

    :param user_profile: The UserProfile instance of the recipient.
    :param table: The Table instance the new player joined.
    :param new_player: The UserProfile instance of the player who joined.
    """
    lang = user_profile.preferred_language or settings.LANGUAGE_CODE
    table_url = settings.DOMAIN_URL + reverse('table-detail', kwargs={'slug': table.slug})

    context = {
        'user_profile': user_profile,
        'title': table.display_title,
        'game': table.game,
        'new_player_nickname': new_player.nickname,
        'button_href': table_url,
    }
    with translation.override(lang):
        text_content = render_to_string('emails/email_notification_new_player.html', context=context)
        html_content = render_to_string('emails/email_notification_new_player_html.html', context=context)
        subject = str(messages.EMAIL_SUBJECT_NOTIFICATION_NEW_PLAYER)

    send_mail(
        subject,
        text_content,
        settings.DEFAULT_FROM_EMAIL,
        [user_profile.user.email],
        html_message=html_content,
    )


def send_batch_notification_new_messages(user_profile, total_unread, table_details):
    if not user_profile.user.email:
        return
    """
    Sends a batch email notification to the user about unread messages.

    :param user_profile: The UserProfile instance of the user receiving the email.
    :param total_unread: The total number of unread messages.
    :param table_details: A list of details about tables with unread messages.
    """
    subject = f"Hai {total_unread} nuovi messaggi non letti"
    context = {
        'user_profile': user_profile,
        'total_unread': total_unread,
        'table_details': table_details,
    }
    text_content = render_to_string('emails/email_batch_notification_new_comments.html', context=context)
    html_content = render_to_string('emails/email_batch_notification_new_comments_html.html', context=context)

    send_mail(
        subject=subject,
        message=text_content,
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[user_profile.user.email],
        html_message=html_content,
        fail_silently=False,
    )



def send_notification_document_signed(user_profile, signed):
    """
    Tells a manager of the location that a member signed an online document.
    The email carries no personal data beyond the name: the PDF stays behind
    the member page, which checks permissions.

    :param user_profile: The UserProfile of the manager to notify.
    :param signed: The SignedMembershipDocument just created.
    """
    if not user_profile.user.email:
        return
    member = signed.member
    location = member.location
    lang = user_profile.preferred_language or settings.LANGUAGE_CODE
    context = {
        'member_name': member.full_name,
        'document_name': signed.document_name,
        'location_name': location.name,
        'in_person': signed.collected_by_id is not None,
        'button_href': settings.DOMAIN_URL + reverse(
            'location-member-detail', kwargs={'slug': location.slug, 'member_uuid': member.uuid}),
    }
    with translation.override(lang):
        subject = f"{messages.EMAIL_SUBJECT_DOCUMENT_SIGNED}: {signed.document_name}"
        text_content = render_to_string('emails/email_notification_document_signed.html', context=context)
        html_content = render_to_string('emails/email_notification_document_signed_html.html', context=context)
    send_mail(
        subject,
        text_content,
        settings.DEFAULT_FROM_EMAIL,
        [user_profile.user.email],
        html_message=html_content,
    )


def send_notification_festival_link(user_profile, link_request, *, accepted=False, to_event_side=True):
    """
    Tells a manager about a link between a festival and an event: an invitation or a request
    waiting for their answer, or (`accepted`) the answer to the one their side sent.

    :param user_profile: The UserProfile of the manager to notify.
    :param link_request: The FestivalLinkRequest (possibly already deleted, once accepted).
    :param to_event_side: True for the event's location managers, False for the festival's managers.
    """
    if not user_profile.user.email:
        return
    event, festival = link_request.event, link_request.festival
    if to_event_side:
        kind = 'request_accepted' if accepted else 'invitation'
        href = reverse('event-manage-festival', kwargs={'slug': event.slug})
    else:
        kind = 'invitation_accepted' if accepted else 'request'
        href = reverse('festival-manage-events', kwargs={'slug': festival.slug})
        if not accepted:
            href += '#incoming-requests'
    subjects = {
        'invitation': messages.EMAIL_SUBJECT_FESTIVAL_INVITATION,
        'request': messages.EMAIL_SUBJECT_INITIATIVE_REQUEST,
        'invitation_accepted': messages.EMAIL_SUBJECT_FESTIVAL_INVITATION_ACCEPTED,
        'request_accepted': messages.EMAIL_SUBJECT_INITIATIVE_REQUEST_ACCEPTED,
    }
    lang = user_profile.preferred_language or settings.LANGUAGE_CODE
    context = {
        'kind': kind,
        'event_name': event.name,
        'festival_name': festival.name,
        'location_name': event.organizer_location.name if event.organizer_location_id else '',
        'button_href': settings.DOMAIN_URL + href,
    }
    with translation.override(lang):
        subject = f"{subjects[kind]}: {festival.name}"
        text_content = render_to_string('emails/email_notification_festival_link.html', context=context)
        html_content = render_to_string('emails/email_notification_festival_link_html.html', context=context)
    send_mail(
        subject,
        text_content,
        settings.DEFAULT_FROM_EMAIL,
        [user_profile.user.email],
        html_message=html_content,
    )


def send_notification_membership_request(manager_profile, membership):
    """Tells a manager of the location that a user requested membership."""
    if not manager_profile.user.email:
        return
    member = membership.member
    location = member.location
    lang = manager_profile.preferred_language or settings.LANGUAGE_CODE
    context = {
        'manager_name': manager_profile.nickname,
        'member_name': member.full_name,
        'location_name': location.name,
        'notes': membership.notes,
        'button_href': settings.DOMAIN_URL + reverse(
            'location-member-detail', kwargs={'slug': location.slug, 'member_uuid': member.uuid}),
    }
    with translation.override(lang):
        subject = f"{messages.EMAIL_SUBJECT_MEMBERSHIP_REQUEST}: {location.name}"
        text_content = render_to_string('emails/email_notification_membership_request.html', context=context)
        html_content = render_to_string('emails/email_notification_membership_request_html.html', context=context)
    send_mail(
        subject,
        text_content,
        settings.DEFAULT_FROM_EMAIL,
        [manager_profile.user.email],
        html_message=html_content,
    )


def send_notification_membership_decision(user_profile, membership, *, approved):
    """Tells the user that their membership request was approved or not accepted."""
    if not user_profile.user.email:
        return
    location = membership.member.location
    lang = user_profile.preferred_language or settings.LANGUAGE_CODE
    href = reverse('location-detail', kwargs={'slug': location.slug}) if approved else reverse('account-memberships')
    context = {
        'nickname': user_profile.nickname,
        'location_name': location.name,
        'approved': approved,
        'start_date': membership.start_date,
        'end_date': membership.end_date,
        'button_href': settings.DOMAIN_URL + href,
    }
    with translation.override(lang):
        subject_prefix = (messages.EMAIL_SUBJECT_MEMBERSHIP_APPROVED if approved
                          else messages.EMAIL_SUBJECT_MEMBERSHIP_REJECTED)
        subject = f"{subject_prefix}: {location.name}"
        text_content = render_to_string('emails/email_notification_membership_decision.html', context=context)
        html_content = render_to_string('emails/email_notification_membership_decision_html.html', context=context)
    send_mail(
        subject,
        text_content,
        settings.DEFAULT_FROM_EMAIL,
        [user_profile.user.email],
        html_message=html_content,
    )


def send_member_invite(member, invite_url, *, language=None):
    """
    Send a signed link inviting an unlinked Member to connect their Board-Gamers account
    (Phase 3c of docs/members-import-plan.md). Contains no sensitive personal data beyond
    the member's first name and the association name.
    """
    recipient = (member.email or '').strip()
    if not recipient:
        return
    location = member.location
    lang = language or settings.LANGUAGE_CODE
    context = {
        'first_name': member.first_name,
        'location_name': location.name,
        'button_href': invite_url,
    }
    with translation.override(lang):
        subject = f"{messages.EMAIL_SUBJECT_MEMBER_INVITE}: {location.name}"
        text_content = render_to_string('emails/email_member_invite.html', context=context)
        html_content = render_to_string('emails/email_member_invite_html.html', context=context)
    send_mail(
        subject,
        text_content,
        settings.DEFAULT_FROM_EMAIL,
        [recipient],
        html_message=html_content,
    )
