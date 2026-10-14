import asyncio

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from shared.config import config
from shared.db import async_engine_kwargs
from shared.models import Quest, QuestCategory, RelationshipStage

INITIAL_QUESTS = [
    {
        "quest_key": "intro_name",
        "title": "Знакомство",
        "description": "Рассказать о себе - имя, чем занимаешься",
        "achievement_name": "Первый шаг",
        "category": QuestCategory.deep_talk,
        "required_stage": RelationshipStage.stranger,
        "trigger_hints": "Пользователь представился, назвал своё имя или рассказал чем занимается",
        "closeness_reward": 5,
        "trust_reward": 3,
        "affection_reward": 2,
        "priority": 100,
    },
    {
        "quest_key": "intro_city",
        "title": "Откуда ты?",
        "description": "Рассказать откуда родом или где живёшь",
        "achievement_name": "Географическая близость",
        "category": QuestCategory.deep_talk,
        "required_stage": RelationshipStage.stranger,
        "trigger_hints": "Пользователь рассказал откуда он, назвал город или страну",
        "closeness_reward": 3,
        "trust_reward": 2,
        "affection_reward": 2,
        "priority": 90,
    },
    {
        "quest_key": "first_joke",
        "title": "Первая шутка",
        "description": "Пошутить или посмеяться вместе",
        "achievement_name": "Чувство юмора",
        "category": QuestCategory.humor,
        "required_stage": RelationshipStage.stranger,
        "trigger_hints": "Пользователь пошутил, рассказал смешную историю или посмеялся над шуткой Ани",
        "closeness_reward": 4,
        "trust_reward": 2,
        "affection_reward": 3,
        "priority": 85,
    },
    {
        "quest_key": "hobby_talk",
        "title": "Общие интересы",
        "description": "Обсудить хобби и увлечения",
        "achievement_name": "Родственные души",
        "category": QuestCategory.deep_talk,
        "required_stage": RelationshipStage.acquaintance,
        "trigger_hints": "Пользователь рассказал о своём хобби, увлечениях, чем любит заниматься в свободное время",
        "closeness_reward": 5,
        "trust_reward": 3,
        "affection_reward": 4,
        "priority": 80,
    },
    {
        "quest_key": "music_taste",
        "title": "Музыкальные вкусы",
        "description": "Поделиться любимой музыкой",
        "achievement_name": "Меломан",
        "category": QuestCategory.deep_talk,
        "required_stage": RelationshipStage.acquaintance,
        "trigger_hints": "Пользователь рассказал о любимой музыке, исполнителях, песнях или жанрах",
        "closeness_reward": 4,
        "trust_reward": 2,
        "affection_reward": 3,
        "priority": 75,
    },
    {
        "quest_key": "work_life",
        "title": "Рабочие будни",
        "description": "Рассказать о работе или учёбе",
        "achievement_name": "Трудовые будни",
        "category": QuestCategory.deep_talk,
        "required_stage": RelationshipStage.acquaintance,
        "trigger_hints": "Пользователь рассказал о своей работе, учёбе, профессии или карьере",
        "closeness_reward": 4,
        "trust_reward": 4,
        "affection_reward": 2,
        "priority": 70,
    },
    {
        "quest_key": "childhood_memory",
        "title": "Детские воспоминания",
        "description": "Поделиться воспоминаниями из детства",
        "achievement_name": "Машина времени",
        "category": QuestCategory.childhood,
        "required_stage": RelationshipStage.friend,
        "trigger_hints": "Пользователь рассказал историю из детства, вспомнил что-то из прошлого, детские воспоминания",
        "closeness_reward": 6,
        "trust_reward": 5,
        "affection_reward": 4,
        "priority": 65,
    },
    {
        "quest_key": "family_story",
        "title": "О семье",
        "description": "Рассказать о семье и близких",
        "achievement_name": "Семейные узы",
        "category": QuestCategory.family,
        "required_stage": RelationshipStage.friend,
        "trigger_hints": "Пользователь рассказал о родителях, братьях/сёстрах, семье, родственниках",
        "closeness_reward": 6,
        "trust_reward": 6,
        "affection_reward": 4,
        "priority": 60,
    },
    {
        "quest_key": "dream_talk",
        "title": "Мечты и планы",
        "description": "Поделиться мечтами и планами на будущее",
        "achievement_name": "Мечтатель",
        "category": QuestCategory.dreams,
        "required_stage": RelationshipStage.friend,
        "trigger_hints": "Пользователь рассказал о своих мечтах, целях, планах на будущее, о чём мечтает",
        "closeness_reward": 5,
        "trust_reward": 5,
        "affection_reward": 5,
        "priority": 55,
    },
    {
        "quest_key": "fear_reveal",
        "title": "О страхах",
        "description": "Рассказать о своих страхах",
        "achievement_name": "Доверие",
        "category": QuestCategory.fears,
        "required_stage": RelationshipStage.close_friend,
        "trigger_hints": "Пользователь признался в своих страхах, тревогах, чего боится",
        "closeness_reward": 7,
        "trust_reward": 8,
        "affection_reward": 5,
        "priority": 50,
    },
    {
        "quest_key": "past_relationship",
        "title": "Прошлые отношения",
        "description": "Поговорить о прошлых отношениях",
        "achievement_name": "Открытое сердце",
        "category": QuestCategory.relationships,
        "required_stage": RelationshipStage.close_friend,
        "trigger_hints": "Пользователь рассказал о бывших отношениях, прошлой любви, расставании",
        "closeness_reward": 6,
        "trust_reward": 7,
        "affection_reward": 6,
        "priority": 45,
    },
    {
        "quest_key": "support_moment",
        "title": "Поддержка",
        "description": "Поддержать в трудную минуту или получить поддержку",
        "achievement_name": "Плечо друга",
        "category": QuestCategory.support,
        "required_stage": RelationshipStage.close_friend,
        "trigger_hints": "Пользователь поделился проблемами и получил поддержку, или поддержал Аню в трудный момент",
        "closeness_reward": 8,
        "trust_reward": 7,
        "affection_reward": 7,
        "priority": 40,
    },
    {
        "quest_key": "first_compliment",
        "title": "Первый комплимент",
        "description": "Сделать искренний комплимент",
        "achievement_name": "Сладкие слова",
        "category": QuestCategory.flirt,
        "required_stage": RelationshipStage.close_friend,
        "trigger_hints": "Пользователь сделал комплимент внешности, характеру или способностям Ани",
        "closeness_reward": 5,
        "trust_reward": 4,
        "affection_reward": 8,
        "priority": 35,
    },
    {
        "quest_key": "late_night_talk",
        "title": "Ночной разговор",
        "description": "Поговорить поздно ночью о чём-то личном",
        "achievement_name": "Полуночники",
        "category": QuestCategory.secrets,
        "required_stage": RelationshipStage.romantic,
        "trigger_hints": "Разговор происходит поздно ночью (после 23:00) на личные темы",
        "closeness_reward": 8,
        "trust_reward": 6,
        "affection_reward": 8,
        "priority": 30,
    },
    {
        "quest_key": "shared_secret",
        "title": "Общий секрет",
        "description": "Поделиться секретом или создать общий",
        "achievement_name": "Хранитель тайн",
        "category": QuestCategory.secrets,
        "required_stage": RelationshipStage.romantic,
        "trigger_hints": "Пользователь рассказал секрет, что-то личное что никому не рассказывал",
        "closeness_reward": 10,
        "trust_reward": 10,
        "affection_reward": 8,
        "priority": 25,
    },
]


async def seed_quests():
    engine = create_async_engine(config.database_url, **async_engine_kwargs(config.database_url))
    async_session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with async_session() as session:
        result = await session.execute(select(Quest).limit(1))
        if result.scalar_one_or_none():
            print("Quests already seeded, skipping...")
            return

        for quest_data in INITIAL_QUESTS:
            quest = Quest(**quest_data)
            session.add(quest)

        await session.commit()
        print(f"Seeded {len(INITIAL_QUESTS)} quests successfully!")

    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(seed_quests())
