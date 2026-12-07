import os
import uuid
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv
from flask import Flask, render_template, request, redirect, url_for, flash
from flask_login import (
    LoginManager,
    UserMixin,
    current_user,
    login_required,
    login_user,
    logout_user,
)
from flask_sqlalchemy import SQLAlchemy
from flask_wtf.csrf import CSRFProtect
from PIL import Image, UnidentifiedImageError
from werkzeug.security import check_password_hash, generate_password_hash


load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

UPLOAD_FOLDER = BASE_DIR / "static" / "uploads"
UPLOAD_FOLDER.mkdir(parents=True, exist_ok=True)

ADMIN_USERNAME = os.getenv(
    "ADMIN_USERNAME",
    "Кристаллические слёзы"
).strip().casefold()

ADMIN_INITIAL_PASSWORD = os.getenv("ADMIN_INITIAL_PASSWORD", "")

CRITERIA = [f"Критерий {i}" for i in range(1, 11)]
NOMINATIONS = {
    "song_month": "Песня месяца",
    "artist_month": "Артист месяца",
    "cover_month": "Обложка месяца",
}

IMAGE_EXTENSIONS = {"jpg", "jpeg", "png", "webp"}
AUDIO_EXTENSIONS = {"mp3", "wav", "ogg", "m4a", "webm"}
MAX_IMAGE_SIZE = 5 * 1024 * 1024
MAX_AUDIO_SIZE = 30 * 1024 * 1024

app = Flask(__name__)
app.config["SECRET_KEY"] = os.getenv("SECRET_KEY", "local-only-change-this")
app.config["SQLALCHEMY_DATABASE_URI"] = (
    "sqlite:///" + str(BASE_DIR / "crystal_tears.db")
)
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["MAX_CONTENT_LENGTH"] = 36 * 1024 * 1024

db = SQLAlchemy(app)
CSRFProtect(app)

login_manager = LoginManager(app)
login_manager.login_view = "account"
login_manager.login_message = "Войди в аккаунт, чтобы продолжить."
login_manager.login_message_category = "info"


class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)


class Song(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    artist = db.Column(db.String(120), nullable=False)
    title = db.Column(db.String(120), nullable=False)
    cover = db.Column(db.String(120))
    audio = db.Column(db.String(120))
    genius_url = db.Column(db.String(500))
    status = db.Column(db.String(20), nullable=False, default="pending")
    created_at = db.Column(db.DateTime, server_default=db.func.now())

    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    author = db.relationship("User", backref="songs")

    rating = db.relationship(
        "Rating",
        backref="song",
        uselist=False,
        cascade="all, delete-orphan",
        lazy=True,
    )

    @property
    def total_score(self):
        if self.rating is None or not self.rating.scores:
            return None
        return sum(self.rating.scores)

    @property
    def average_score(self):
        if self.rating is None or not self.rating.scores:
            return None
        return sum(self.rating.scores) / len(self.rating.scores)


class Rating(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    song_id = db.Column(db.Integer, db.ForeignKey("song.id"), unique=True, nullable=False)
    scores = db.Column(db.JSON, nullable=False)
    nominations = db.Column(db.JSON, nullable=False, default=list)
    updated_at = db.Column(db.DateTime, server_default=db.func.now(),
                           onupdate=db.func.now())


@login_manager.user_loader
def load_user(user_id):
    try:
        return db.session.get(User, int(user_id))
    except (TypeError, ValueError):
        return None


def is_admin():
    return (
        current_user.is_authenticated
        and bool(ADMIN_USERNAME)
        and current_user.username.casefold() == ADMIN_USERNAME
    )


def make_admin_if_configured():
    if not ADMIN_INITIAL_PASSWORD:
        print("Администратор не создан: заполни ADMIN_INITIAL_PASSWORD в .env.")
        return

    admin = User.query.filter_by(username=ADMIN_USERNAME).first()

    # Если в старой базе остался прежний аккаунт pink_owner,
    # переименовываем его и задаём пароль из .env один раз.
    if admin is None:
        old_admin = User.query.filter_by(username="pink_owner").first()

        if old_admin:
            old_admin.username = ADMIN_USERNAME
            old_admin.set_password(ADMIN_INITIAL_PASSWORD)
            db.session.commit()
            print("Старый аккаунт администратора обновлён.")
            return

        admin = User(username=ADMIN_USERNAME)
        admin.set_password(ADMIN_INITIAL_PASSWORD)
        db.session.add(admin)
        db.session.commit()
        print("Аккаунт администратора создан.")
        return

    print("Аккаунт администратора уже существует; пароль не менялся.")

def save_upload(upload, extensions, max_size, is_image=False):
    if not upload or not upload.filename:
        return None

    extension = Path(upload.filename).suffix.lower().lstrip(".")
    if extension not in extensions:
        raise ValueError("Формат файла не поддерживается.")

    upload.stream.seek(0, os.SEEK_END)
    size = upload.stream.tell()
    upload.stream.seek(0)

    if size > max_size:
        raise ValueError("Файл слишком большой.")

    if is_image:
        try:
            image = Image.open(upload.stream)
            image.verify()
            upload.stream.seek(0)
            image = Image.open(upload.stream).convert("RGB")
            image.thumbnail((1600, 1600))
            filename = f"{uuid.uuid4().hex}.jpg"
            image.save(UPLOAD_FOLDER / filename, "JPEG", quality=88, optimize=True)
            return filename
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
            raise ValueError("Не удалось прочитать изображение.")
    else:
        filename = f"{uuid.uuid4().hex}.{extension}"
        upload.save(UPLOAD_FOLDER / filename)
        return filename


def remove_upload(filename):
    if filename:
        path = UPLOAD_FOLDER / filename
        if path.is_file():
            path.unlink()


def valid_genius_url(value):
    if not value:
        return True

    parsed = urlparse(value.strip())
    host = (parsed.hostname or "").lower()

    return (
        parsed.scheme == "https"
        and host in {"genius.com", "www.genius.com"}
        and bool(parsed.path.strip("/"))
        and "lyrics" in parsed.path.lower()
    )


def published_songs():
    songs = Song.query.filter_by(status="published").all()
    songs.sort(
        key=lambda song: (
            song.total_score if song.total_score is not None else -1,
            song.created_at or 0,
        ),
        reverse=True,
    )
    return songs


@app.context_processor
def inject_global_values():
    return {
        "is_admin": is_admin(),
        "admin_username": ADMIN_USERNAME,
    }


@app.route("/")
def index():
    return redirect(url_for("leaderboard"))


@app.route("/account", methods=["GET", "POST"])
def account():
    if current_user.is_authenticated:
        return redirect(url_for("profile"))

    mode = request.args.get("mode", "login")

    if request.method == "POST":
        mode = request.form.get("mode", "login")
        username = request.form.get("username", "").strip().casefold()
        password = request.form.get("password", "")

        if mode == "register":
            if not username or len(username) > 80:
                flash("Укажи логин длиной до 80 символов.", "error")
            elif len(password) < 8:
                flash("Пароль должен быть не короче 8 символов.", "error")
            elif username == ADMIN_USERNAME:
                flash("Этот логин зарезервирован.", "error")
            elif User.query.filter_by(username=username).first():
                flash("Такой логин уже занят.", "error")
            else:
                user = User(username=username)
                user.set_password(password)
                db.session.add(user)
                db.session.commit()
                login_user(user)
                flash("Аккаунт создан.", "success")
                return redirect(url_for("profile"))

        elif mode == "login":
            user = User.query.filter_by(username=username).first()
            if user and user.check_password(password):
                login_user(user)
                return redirect(url_for("profile"))
            flash("Неверный логин или пароль.", "error")

    if mode not in {"login", "register"}:
        mode = "login"

    return render_template("auth.html", title="Аккаунт", mode=mode)


@app.route("/logout", methods=["POST"])
@login_required
def logout():
    logout_user()
    return redirect(url_for("leaderboard"))


@app.route("/submit", methods=["GET", "POST"])
@login_required
def submit_song():
    if request.method == "POST":
        artist = request.form.get("artist", "").strip()
        title = request.form.get("title", "").strip()
        genius_url = request.form.get("genius_url", "").strip()

        if not artist or not title:
            flash("Заполни исполнителя и название песни.", "error")
            return render_template("submit.html", title="Загрузить песню")

        if genius_url and not valid_genius_url(genius_url):
            flash("Принимается только HTTPS-ссылка на текст песни на Genius.", "error")
            return render_template("submit.html", title="Загрузить песню")

        cover = audio = None
        try:
            cover = save_upload(
                request.files.get("cover"),
                IMAGE_EXTENSIONS,
                MAX_IMAGE_SIZE,
                is_image=True,
            )
            audio = save_upload(
                request.files.get("audio"),
                AUDIO_EXTENSIONS,
                MAX_AUDIO_SIZE,
            )

            song = Song(
                artist=artist,
                title=title,
                cover=cover,
                audio=audio,
                genius_url=genius_url or None,
                status="pending",
                user_id=current_user.id,
            )
            db.session.add(song)
            db.session.commit()
            flash("Заявка отправлена администратору на оценку.", "success")
            return redirect(url_for("profile"))

        except ValueError as error:
            remove_upload(cover)
            remove_upload(audio)
            flash(str(error), "error")

    return render_template("submit.html", title="Загрузить песню")


@app.route("/leaderboard")
def leaderboard():
    songs = published_songs()
    positions = {song.id: i + 1 for i, song in enumerate(songs)}

    awards = {
        key: [
            song for song in songs
            if song.rating and key in (song.rating.nominations or [])
        ]
        for key in ("song_month", "artist_month", "cover_month")
    }

    return render_template(
        "leaderboard.html",
        title="Лидерборд",
        songs=songs,
        positions=positions,
        criteria=CRITERIA,
        nominations=NOMINATIONS,
        awards=awards,
    )


@app.route("/profile")
@login_required
def profile():
    return redirect(url_for("user_profile", user_id=current_user.id))


@app.route("/users/<int:user_id>")
def user_profile(user_id):
    user = db.get_or_404(User, user_id)
    own_profile = current_user.is_authenticated and current_user.id == user.id
    admin_view = is_admin()

    query = Song.query.filter_by(user_id=user.id)
    if not own_profile and not admin_view:
        query = query.filter_by(status="published")

    songs = query.order_by(Song.created_at.desc()).all()
    ranked = published_songs()
    positions = {song.id: i + 1 for i, song in enumerate(ranked)}

    return render_template(
        "profile.html",
        title="Профиль",
        profile_user=user,
        songs=songs,
        positions=positions,
        own_profile=own_profile,
        is_admin=admin_view,
    )


@app.route("/admin/requests")
@login_required
def admin_requests():
    if not is_admin():
        flash("Эта страница доступна только администратору.", "error")
        return redirect(url_for("leaderboard"))

    songs = Song.query.filter_by(status="pending").order_by(
        Song.created_at.asc()
    ).all()

    return render_template(
        "admin_requests.html",
        title="Заявки",
        songs=songs,
    )


@app.route("/admin/rate/<int:song_id>", methods=["GET", "POST"])
@login_required
def admin_rate_song(song_id):
    if not is_admin():
        flash("Оценивать песни может только администратор.", "error")
        return redirect(url_for("leaderboard"))

    song = db.get_or_404(Song, song_id)
    if song.user_id == current_user.id:
        flash("Свою песню оценить нельзя.", "error")
        return redirect(url_for("admin_requests"))

    rating = song.rating

    if request.method == "POST":
        try:
            scores = [
                int(request.form.get(f"score_{number}", ""))
                for number in range(1, 11)
            ]
            if any(score < 0 or score > 10 for score in scores):
                raise ValueError
        except ValueError:
            flash("Заполни все 10 оценок целыми числами от 0 до 10.", "error")
            return render_template(
                "rate.html",
                title="Оценить песню",
                song=song,
                criteria=CRITERIA,
                nominations=NOMINATIONS,
                rating=rating,
            )

        selected_nominations = [
            key for key in NOMINATIONS
            if request.form.get(key) == "on"
        ]

        if rating is None:
            rating = Rating(song_id=song.id, scores=scores)
            db.session.add(rating)

        rating.scores = scores
        rating.nominations = selected_nominations
        song.status = "published"
        db.session.commit()

        flash("Оценка сохранена, песня опубликована в лидерборде.", "success")
        return redirect(url_for("admin_requests"))

    return render_template(
        "rate.html",
        title="Оценить песню",
        song=song,
        criteria=CRITERIA,
        nominations=NOMINATIONS,
        rating=rating,
    )


@app.route("/admin/delete/<int:song_id>", methods=["POST"])
@login_required
def admin_delete_song(song_id):
    if not is_admin():
        flash("Удалять песни может только администратор.", "error")
        return redirect(url_for("leaderboard"))

    song = db.get_or_404(Song, song_id)
    remove_upload(song.cover)
    remove_upload(song.audio)
    db.session.delete(song)
    db.session.commit()

    flash("Песня удалена.", "success")
    return redirect(url_for("admin_requests"))


@app.route("/change-password", methods=["POST"])
@login_required
def change_password():
    if not is_admin():
        flash("Сменить пароль может только администратор.", "error")
        return redirect(url_for("profile"))

    old_password = request.form.get("old_password", "")
    new_password = request.form.get("new_password", "")
    confirm_password = request.form.get("confirm_password", "")

    if not current_user.check_password(old_password):
        flash("Старый пароль указан неверно.", "error")
    elif len(new_password) < 12:
        flash("Новый пароль должен быть не короче 12 символов.", "error")
    elif new_password != confirm_password:
        flash("Новые пароли не совпадают.", "error")
    else:
        current_user.set_password(new_password)
        db.session.commit()
        flash("Пароль изменён.", "success")

    return redirect(url_for("profile"))


@app.errorhandler(413)
def request_too_large(_error):
    flash("Размер загрузки превышает лимит.", "error")
    return redirect(url_for("submit_song"))


with app.app_context():
    db.create_all()
    make_admin_if_configured()


if __name__ == "__main__":
    # Локальный тестовый адрес. Для постоянной работы нужен хостинг.
    app.run(host="127.0.0.1", port=5000, debug=True)