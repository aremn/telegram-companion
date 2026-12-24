"""Everything about one user: summary, persona settings, reference photo and quests."""

from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path

import streamlit as st
from PIL import Image
from sqlalchemy import func

from admin.app.data import (
    db_session_scope,
    display_name,
    format_timestamp,
    load_user_preferences,
    project_root,
    save_user_preferences,
)
from shared.models import (
    Message,
    PersonaState,
    Quest,
    QuestStatus,
    Task,
    TaskStatus,
    User,
    UserQuest,
)
from shared.persona import PREFERENCE_PREFIX, default_persona

# Field of PersonaProfile, label, widget.
PERSONA_FIELDS = [
    ("name", "Name", st.text_input),
    ("age", "Age", st.text_input),
    ("city", "City (nominative)", st.text_input),
    ("city_in", "City (locative, as in «живёшь в ...»)", st.text_input),
    ("area", "Area / district", st.text_input),
    ("job", "Occupation", st.text_input),
    ("intro", "Intro (short bio line)", st.text_area),
    ("bio", "Bio / Description", st.text_area),
    ("traits", "Traits (comma separated)", st.text_area),
    ("languages", "Languages", st.text_input),
    ("extra_rules", "Extra persona rules (one per line)", st.text_area),
]

PHOTO_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}


def show_user(user_id: int) -> None:
    with db_session_scope() as session:
        user = session.get(User, user_id)
        if not user:
            return
        persona = session.query(PersonaState).filter(PersonaState.user_id == user_id).first()
        preferences = load_user_preferences(session, user_id)

    st.markdown("---")
    summary, state = st.columns(2)
    with summary:
        _summary(user)
    with state:
        _persona_state(persona)
    _persona_settings(user_id, preferences)
    _reference_photo(user_id, preferences)
    _quests(user_id)
    st.markdown("---")


def _summary(user: User) -> None:
    with db_session_scope() as session:
        pending_tasks = (
            session.query(func.count(Task.id))
            .filter(Task.user_id == user.id, Task.status == TaskStatus.pending)
            .scalar()
        )

        message_count = (
            session.query(func.count(Message.id)).filter(Message.user_id == user.id).scalar()
        )

    st.subheader(display_name(user))
    if user.telegram_username:
        st.write(f"**Username:** @{user.telegram_username}")
    st.write(f"**Telegram ID:** {user.telegram_id}")
    st.write(f"**User ID:** {user.id}")
    if user.metrika_id:
        st.write(f"**Metrika:** {user.metrika_id}")
    st.write(f"**Created:** {format_timestamp(user.created_at_ts)}")
    st.write(f"**Messages:** {message_count}")
    st.write(f"**Pending tasks:** {pending_tasks or 0}")
    if user.location:
        st.write(f"**Location:** {user.location}")
    if user.timezone:
        st.write(f"**Timezone:** {user.timezone}")


def _persona_state(persona: PersonaState | None) -> None:
    st.subheader("Persona State")
    if persona:
        st.write(f"**Relationship:** {persona.relationship_stage.value}")
        st.write(f"**Mood:** {persona.current_mood.value}")
        if persona.mood_reason:
            st.write(f"**Mood reason:** {persona.mood_reason}")
        st.write(f"**Energy:** {persona.energy_level}/10")
        st.progress(persona.closeness / 100, text=f"Closeness: {persona.closeness}%")
        st.progress(persona.trust / 100, text=f"Trust: {persona.trust}%")
        st.progress(persona.affection / 100, text=f"Affection: {persona.affection}%")
    else:
        st.info("No persona state yet")


def _persona_settings(user_id: int, preferences: dict[str, str]) -> None:
    st.subheader("Persona Settings")
    with st.form(key=f"persona_settings_{user_id}"):
        values = {}
        for field, label, widget in PERSONA_FIELDS:
            key = PREFERENCE_PREFIX + field
            values[key] = widget(
                label,
                value=preferences.get(key, ""),
                placeholder=getattr(default_persona(), field),
            )
        save = st.form_submit_button("Save persona settings")
    if save:
        save_user_preferences(user_id, values)
        st.rerun()

    if st.button("Reset persona settings to defaults", key=f"reset_persona_{user_id}"):
        save_user_preferences(user_id, dict.fromkeys(values, ""))
        st.rerun()


def _reference_photo(user_id: int, preferences: dict[str, str]) -> None:
    st.subheader("Reference Photo")
    # An absolute path in the preference replaces the project root.
    directory = project_root() / (
        preferences.get("persona_reference_dir", "").strip()
        or f"var/reference_photos/user_{user_id}"
    )
    st.caption(f"Directory: {directory}")
    names = sorted((path.name for path in _photos(directory)), key=str.lower)

    if names:
        saved = preferences.get("persona_reference_file", "").strip()
        name = st.selectbox(
            "Active reference photo",
            names,
            index=names.index(saved) if saved in names else 0,
            key=f"reference_select_{user_id}",
        )
        st.image(str(directory / name), width=240)
        if st.button("Use selected reference photo", key=f"use_ref_{user_id}"):
            _use_photo(user_id, directory / name)
    else:
        st.info("No reference photos uploaded yet.")

    uploaded = st.file_uploader(
        "Upload reference photo",
        type=[extension[1:] for extension in sorted(PHOTO_EXTENSIONS)],
        key=f"reference_upload_{user_id}",
    )
    replace = st.checkbox("Replace existing photos", value=True, key=f"reference_replace_{user_id}")
    if st.button("Save uploaded photo", key=f"reference_save_{user_id}"):
        if uploaded is None:
            st.warning("Upload a photo first.")
            return
        try:
            photo = save_photo(directory, uploaded.name, uploaded.getvalue(), replace=replace)
        except (OSError, SyntaxError) as error:  # Pillow raises both for a damaged file
            st.error(f"The photo was not saved: {error}")
            return
        _use_photo(user_id, photo)


def _photos(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    return [path for path in directory.iterdir() if path.suffix.lower() in PHOTO_EXTENSIONS]


def save_photo(directory: Path, name: str, content: bytes, *, replace: bool) -> Path:
    """The old photos are removed only after the new one is written. Raises if it is not a photo."""
    with Image.open(BytesIO(content)) as image:
        image.load()
    directory.mkdir(parents=True, exist_ok=True)
    source = Path(name)
    stamp = "" if replace else datetime.now(tz=UTC).strftime("_%Y%m%d_%H%M%S")
    target = directory / f"{source.stem}{stamp}{source.suffix.lower()}"
    unfinished = target.with_name(f"{target.name}.part")
    unfinished.write_bytes(content)
    unfinished.replace(target)
    if replace:
        for path in _photos(directory):
            if not path.samefile(target):
                path.unlink()
    return target


def _use_photo(user_id: int, photo: Path) -> None:
    root = project_root()
    directory = photo.parent
    if directory.is_relative_to(root):
        directory = directory.relative_to(root)
    save_user_preferences(
        user_id,
        {"persona_reference_dir": str(directory), "persona_reference_file": photo.name},
    )
    st.rerun()


def _quests(user_id: int) -> None:
    st.subheader("Quests")
    with db_session_scope() as session:
        user_quests = (
            session.query(UserQuest, Quest)
            .join(Quest, UserQuest.quest_id == Quest.id)
            .filter(UserQuest.user_id == user_id)
            .order_by(Quest.priority.desc())
            .all()
        )

        user_quest_ids = [uq.quest_id for uq, _ in user_quests]
        available_quests = (
            session.query(Quest)
            .filter(Quest.id.notin_(user_quest_ids))
            .order_by(Quest.priority.desc())
            .all()
        )

    if user_quests:
        quests_data = []
        for uq, quest in user_quests:
            status_icon = {
                QuestStatus.locked: "LOCKED",
                QuestStatus.available: "AVAILABLE",
                QuestStatus.in_progress: "IN PROGRESS",
                QuestStatus.completed: "COMPLETED",
            }.get(uq.status, str(uq.status))

            quests_data.append(
                {
                    "status": status_icon,
                    "title": quest.title,
                    "category": quest.category.value,
                    "achievement": quest.achievement_name,
                    "required_stage": quest.required_stage.value,
                    "rewards": f"+{quest.closeness_reward}c / +{quest.trust_reward}t / +{quest.affection_reward}a",
                    "completed_at": format_timestamp(uq.completed_at_ts)
                    if uq.completed_at_ts
                    else "-",
                }
            )

        st.dataframe(
            quests_data,
            column_config={
                "status": st.column_config.TextColumn("Status", width="small"),
                "title": st.column_config.TextColumn("Title", width="medium"),
                "category": st.column_config.TextColumn("Category", width="small"),
                "achievement": st.column_config.TextColumn("Achievement", width="medium"),
                "required_stage": st.column_config.TextColumn("Required Stage", width="small"),
                "rewards": st.column_config.TextColumn("Rewards", width="small"),
                "completed_at": st.column_config.TextColumn("Completed", width="small"),
            },
            hide_index=True,
            use_container_width=True,
        )
    else:
        st.info("No quests assigned yet")

    if available_quests:
        with st.expander(f"Not unlocked yet ({len(available_quests)})"):
            available_data = []
            for quest in available_quests:
                available_data.append(
                    {
                        "title": quest.title,
                        "category": quest.category.value,
                        "required_stage": quest.required_stage.value,
                        "rewards": f"+{quest.closeness_reward}c / +{quest.trust_reward}t / +{quest.affection_reward}a",
                    }
                )
            st.dataframe(available_data, hide_index=True, use_container_width=True)
