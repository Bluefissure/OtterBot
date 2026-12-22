"""Public community directory and owner-scoped OneBot adoption requests."""

from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.adoption import BotAdoption, PublicBot, curated_bots
from backend.database import session_scope
from backend.identity import User
from backend.web_account import HEADERS, require_origin, require_user


class AdoptionRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                return await handler(request)
            except RequestValidationError:
                # Do not echo unknown fields such as credentials pasted from older clients.
                raise HTTPException(422, "请检查领养信息，不要提交密码、令牌或回调地址。", headers=HEADERS) from None
            except SQLAlchemyError:
                raise HTTPException(503, "领养服务暂时不可用", headers=HEADERS) from None

        return handle


router = APIRouter(prefix="/tata", route_class=AdoptionRoute)
write = [Depends(require_origin)]


class Preferences(BaseModel):
    model_config = ConfigDict(strict=True, str_strip_whitespace=True, extra="forbid")

    name: str = Field(min_length=2, max_length=16, pattern=r"^[^\x00-\x1f\x7f]+$")
    auto_accept_friend: bool
    auto_accept_invite: bool
    public: bool


class Application(Preferences):
    user_id: str = Field(pattern=r"^[1-9][0-9]{4,19}$")


class MyBot(PublicBot):
    id: UUID
    verified: bool
    public: bool


@router.get("")
def directory(request: Request, response: Response) -> list[PublicBot]:
    response.headers["Cache-Control"] = "no-store"
    try:
        bots = curated_bots()
        with Session(request.app.state.engine) as db:
            rows = db.execute(select(
                BotAdoption.name, BotAdoption.user_id, BotAdoption.auto_accept_friend,
                BotAdoption.auto_accept_invite, BotAdoption.public,
            ).where(BotAdoption.verified).order_by(BotAdoption.created_at, BotAdoption.id))
            for row in rows:
                if row.public:
                    bots[row.user_id] = PublicBot.model_validate(row)
                else:
                    bots.pop(row.user_id, None)
        return list(bots.values())
    except (OSError, ValueError):
        raise HTTPException(503, "Community directory unavailable", headers=HEADERS) from None


@router.get("/adoptions")
def dashboard(request: Request, response: Response, user_id: UUID = Depends(require_user)) -> list[MyBot]:
    response.headers.update(HEADERS)
    with Session(request.app.state.engine) as db:
        rows = db.scalars(select(BotAdoption).where(BotAdoption.owner_id == user_id)
                          .order_by(BotAdoption.created_at, BotAdoption.id))
        return [MyBot.model_validate(bot) for bot in rows]


@router.post("/adoptions", dependencies=write, status_code=201)
def apply(request: Request, response: Response, body: Application, user_id: UUID = Depends(require_user)) -> MyBot:
    response.headers.update(HEADERS)
    if body.user_id == "2854203480":
        raise HTTPException(422, "请使用自己的机器人 QQ 号", headers=HEADERS)
    with session_scope(request.app.state.engine) as db:
        # Serialize submissions by account, without disclosing other applicants or private QQs.
        if db.get(User, user_id, with_for_update=True) is None:
            raise HTTPException(401, "请重新登录", headers=HEADERS)
        mine = select(BotAdoption.user_id).where(BotAdoption.owner_id == user_id)
        numbers = db.scalars(mine).all()
        if body.user_id in numbers:
            raise HTTPException(409, "你已提交过这个 QQ 号，请直接更新。", headers=HEADERS)
        if len(numbers) >= 2:
            raise HTTPException(409, "每个账号最多领养两只，待核验的申请也占用名额。", headers=HEADERS)
        bot = BotAdoption(owner_id=user_id, **body.model_dump())
        db.add(bot)
        db.flush()
        return MyBot.model_validate(bot)


def _owned(db: Session, user_id: UUID, adoption_id: UUID) -> BotAdoption:
    bot = db.scalar(select(BotAdoption).where(
        BotAdoption.id == adoption_id, BotAdoption.owner_id == user_id,
    ).with_for_update())
    if bot is None:
        raise HTTPException(404, "记录不存在或已变更，请刷新后重试。", headers=HEADERS)
    return bot


@router.put("/adoptions/{adoption_id}", dependencies=write)
def edit(request: Request, response: Response, adoption_id: UUID, body: Preferences,
         user_id: UUID = Depends(require_user)) -> MyBot:
    response.headers.update(HEADERS)
    with session_scope(request.app.state.engine) as db:
        bot = _owned(db, user_id, adoption_id)
        if (bot.name, bot.auto_accept_friend, bot.auto_accept_invite) != (
            body.name, body.auto_accept_friend, body.auto_accept_invite,
        ):
            # A reviewer holding the old request ID must not approve a different configuration.
            bot.id = uuid4()
            bot.verified = False
            bot.name = body.name
            bot.auto_accept_friend = body.auto_accept_friend
            bot.auto_accept_invite = body.auto_accept_invite
        bot.public = body.public
        return MyBot.model_validate(bot)


@router.delete("/adoptions/{adoption_id}", dependencies=write)
def withdraw(request: Request, adoption_id: UUID, user_id: UUID = Depends(require_user)):
    with session_scope(request.app.state.engine) as db:
        db.delete(_owned(db, user_id, adoption_id))
    return Response(status_code=204, headers=HEADERS)
