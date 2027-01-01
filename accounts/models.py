from django.contrib.auth.models import AbstractUser, BaseUserManager
from django.db import models

# 見本が自動で作る利用者のアドレス。会員登録では受け付けないので、先に取られない
DEMO_DOMAIN = "@demo.example.com"
VISITOR_NAME = "見本のお客様"


class UserManager(BaseUserManager):
    use_in_migrations = True

    def _create(self, email, password, **extra):
        user = self.model(email=self.normalize_email(email).lower(), **extra)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_user(self, email, password=None, **extra):
        return self._create(email, password, **extra)

    def create_superuser(self, email, password=None, **extra):
        extra |= {"is_staff": True, "is_superuser": True, "role": User.Role.MANAGER}
        extra.setdefault("name", "管理者")
        return self._create(email, password, **extra)


class User(AbstractUser):
    class Role(models.TextChoices):
        CUSTOMER = "customer", "お客様"
        VIEWER = "viewer", "店舗（閲覧のみ）"
        MANAGER = "manager", "店舗（操作できる）"

    username = None
    first_name = None
    last_name = None
    email = models.EmailField("メールアドレス", unique=True)
    name = models.CharField("お名前", max_length=50)
    role = models.CharField("役割", max_length=10, choices=Role, default=Role.CUSTOMER)

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = []
    objects = UserManager()

    class Meta:
        verbose_name = verbose_name_plural = "利用者"

    def __str__(self):
        return self.name or self.email

    @property
    def can_view_shop(self):
        return self.role in (self.Role.VIEWER, self.Role.MANAGER)

    @property
    def can_manage_shop(self):
        return self.role == self.Role.MANAGER


class Attempt(models.Model):
    """回数制限のための記録。接続元のアドレスは元に戻せない形にして、1日で消す。"""

    key = models.CharField(max_length=64, db_index=True)
    at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.key[:8]
