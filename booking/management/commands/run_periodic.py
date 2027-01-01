from django.core.management import call_command
from django.core.management.base import BaseCommand

from accounts.limits import forget_old_attempts
from booking.services import resend_failed_mails, send_reminders
from payments.services import reconcile


class Command(BaseCommand):
    help = "定期処理。5分から30分ごとに動かす。支払いの照合、返金のやり直し、前日のお知らせ、メールの再送、期限の切れたログインの記録の削除を行う。"

    def handle(self, *args, **options):
        forget_old_attempts()
        call_command("clearsessions")
        done = reconcile() | {"お知らせ": send_reminders(), "メール再送": resend_failed_mails()}
        self.stdout.write(" ".join(f"{name}={count}" for name, count in done.items()))
