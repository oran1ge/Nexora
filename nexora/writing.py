from collections.abc import Awaitable, Callable
from hashlib import sha256
import json
from pathlib import Path
from uuid import uuid4

from .catalog import Catalog
from .library_models import AGENT_MODEL_OPTION_FIELDS
from .rooms import RoomService
from .store import ChatStore, timestamp
from .studio_jobs import StudioJob, StudioJobs


WRITING_ROLES = ("story-planner", "scene-writer", "continuity-editor", "literary-editor", "room-organizer")
BUSY = {"queued", "running"}


class WritingError(Exception):
    def __init__(self, message: str, status_code: int = 409):
        super().__init__(message)
        self.status_code = status_code


def sections(items: list[tuple[str, str]]) -> str:
    return "\n\n".join(f"## {title}\n{body}" for title, body in items if body)


def verify_revision(row: dict, expected: int) -> None:
    if row["revision"] != expected:
        raise WritingError("已有更新，请刷新后再操作。")


def context_version(inputs: dict) -> str:
    return sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()


class WritingService:
    def __init__(
        self, store: ChatStore, catalog: Catalog, jobs: StudioJobs, rooms: RoomService,
        generate: Callable[[dict, str, str], Awaitable[str]],
    ):
        self.db = store
        self.catalog = catalog
        self.jobs = jobs
        self.rooms = rooms
        self.generate = generate

    async def setup(self) -> None:
        schema = Path(__file__).with_name("writing_schema.sql").read_text(encoding="utf-8")
        await self.db.connection.executescript(schema)
        self.jobs.register("writing_plan", self.run, self.failed)
        self.jobs.register("writing_draft", self.run, self.failed)

    async def project(self, project_id: str) -> None:
        if await self.catalog.project(project_id) is None:
            raise WritingError("项目不存在。", 404)

    async def work(self, project_id: str) -> dict:
        work = await self.db.one("SELECT * FROM writing_works WHERE project_id = ?", (project_id,))
        if work is None:
            raise WritingError("请先建立作品。", 404)
        return work

    async def scene(self, project_id: str, scene_id: str) -> dict:
        scene = await self.db.one(
            "SELECT * FROM writing_scenes WHERE project_id = ? AND id = ?", (project_id, scene_id),
        )
        if scene is None:
            raise WritingError("场景不存在。", 404)
        return scene

    async def previous(self, scene: dict) -> list[dict]:
        rows = await self.db.all(
            """SELECT d.id, s.title, s.chapter, d.version, substr(d.content, -5000) AS excerpt
               FROM writing_scenes s JOIN writing_drafts d ON d.id = s.approved_id
               WHERE s.project_id = ? AND s.position < ? ORDER BY s.position DESC LIMIT 3""",
            (scene["project_id"], scene["position"]),
        )
        return list(reversed(rows))

    @staticmethod
    def inputs(work: dict, scene: dict, previous: list[dict]) -> dict:
        return {
            "work_revision": work["revision"], "scene_revision": scene["revision"],
            "previous_draft_ids": [draft["id"] for draft in previous],
        }

    async def latest_draft(self, scene_id: str) -> dict | None:
        return await self.db.one(
            "SELECT * FROM writing_drafts WHERE scene_id = ? ORDER BY version DESC LIMIT 1", (scene_id,),
        )

    async def job(self, job_id: str | None) -> dict | None:
        if not job_id:
            return None
        return await self.db.one("SELECT status, error FROM studio_jobs WHERE id = ?", (job_id,))

    async def require_idle(self, job_id: str | None) -> None:
        job = await self.job(job_id)
        if job and job["status"] in BUSY:
            raise WritingError("这一项正在执行，请等本次结果。")

    @staticmethod
    def draft_view(draft: dict | None, inputs: dict, *, include_content: bool) -> dict | None:
        if draft is None:
            return None
        view = {key: draft[key] for key in ("id", "version", "created_at")}
        view["stale"] = json.loads(draft["inputs"]) != inputs
        if include_content:
            view["content"] = draft["content"]
        return view

    async def room_ref(self, scene: dict, kind: str, inputs: dict, draft_id: str | None = None) -> dict | None:
        row = await self.db.one(
            """SELECT r.id, r.status, r.summary, r.error, w.inputs, w.draft_id
               FROM writing_rooms w JOIN rooms r ON r.id = w.id
               WHERE w.scene_id = ? AND w.kind = ? ORDER BY w.rowid DESC LIMIT 1""",
            (scene["id"], kind),
        )
        if row is None:
            return None
        stale = json.loads(row.pop("inputs")) != inputs or row["draft_id"] != draft_id
        return {**row, "stale": stale}

    async def scene_view(self, work: dict, scene: dict, *, include_content: bool = False) -> dict:
        inputs = self.inputs(work, scene, await self.previous(scene))
        draft = await self.latest_draft(scene["id"])
        approved = draft if draft and draft["id"] == scene["approved_id"] else await self.db.one(
            "SELECT * FROM writing_drafts WHERE id = ?", (scene["approved_id"],),
        )
        result = {key: scene[key] for key in ("id", "chapter", "title", "brief", "position", "revision")}
        result.update(
            context_version=context_version(inputs),
            draft=self.draft_view(draft, inputs, include_content=include_content),
            approved=self.draft_view(approved, inputs, include_content=include_content),
            review=await self.room_ref(scene, "review", inputs, draft["id"] if draft else None),
            rehearsal=await self.room_ref(scene, "rehearsal", inputs),
            job=await self.job(scene["job_id"]),
        )
        if include_content:
            result["drafts"] = [
                self.draft_view(row, inputs, include_content=True)
                for row in await self.db.all(
                    "SELECT * FROM writing_drafts WHERE scene_id = ? ORDER BY version DESC", (scene["id"],),
                )
            ]
        return result

    async def state_locked(self, project_id: str) -> dict:
        work = await self.db.one("SELECT * FROM writing_works WHERE project_id = ?", (project_id,))
        if work is None:
            return {"work": None, "scenes": [], "chapter_reviews": {}}
        scenes = await self.db.all("SELECT * FROM writing_scenes WHERE project_id = ? ORDER BY position", (project_id,))
        views = [await self.scene_view(work, scene) for scene in scenes]
        chapter_reviews = {}
        for room in await self.db.all(
            """SELECT id, status, summary, error, origin FROM rooms WHERE project_id = ?
               AND json_extract(origin, '$.kind') = 'writing_chapter_review' ORDER BY rowid DESC""", (project_id,),
        ):
            origin = json.loads(room.pop("origin"))
            chapter = origin["chapter"]
            if chapter not in chapter_reviews:
                current_version = self.chapter_version([scene for scene in views if scene["chapter"] == chapter])
                chapter_reviews[chapter] = {**room, "stale": current_version != origin["context_version"]}
        return {
            "work": {**work, "job": await self.job(work["plan_job_id"])},
            "scenes": views,
            "chapter_reviews": chapter_reviews,
        }

    @staticmethod
    def chapter_version(scenes: list[dict]) -> str:
        return context_version({"scenes": [
            (scene["id"], scene["context_version"], (scene["approved"] or {}).get("id")) for scene in scenes
        ]})

    async def start_chapter_review(self, project_id: str, chapter: str, organizer_model: str | None) -> dict:
        async with self.db.transaction():
            await self.project(project_id)
            work = await self.work(project_id)
            state = await self.state_locked(project_id)
            scenes = [scene for scene in state["scenes"] if scene["chapter"] == chapter]
            if not scenes or any(not scene["approved"] or scene["approved"]["stale"] for scene in scenes):
                raise WritingError("请先确认本章各场景的当前正文。")
            previous = state["chapter_reviews"].get(chapter)
            if previous and not previous["stale"] and (
                previous["status"] == "running" or (previous["status"] == "paused" and not previous["error"])
            ):
                return state
            materials = [{
                "title": f"作品设定 v{work['revision']}", "content": sections(self.work_sections(work)),
                "source": "作品设定",
            }]
            for scene in scenes:
                draft = await self.db.one("SELECT * FROM writing_drafts WHERE id = ?", (scene["approved"]["id"],))
                materials.append({
                    "title": f"{scene['title']} v{draft['version']}", "content": draft["content"], "source": draft["id"],
                })
            await self.rooms.create_locked(
                project_id, title=f"{chapter} · 章末审读",
                goal="结合本章各场景的正式稿审读跨场连续性、节奏和伏笔。交付有出处的章末意见。",
                participants=[{"agent_id": role} for role in ("continuity-editor", "literary-editor")],
                materials=materials, organizer_model=organizer_model,
                origin={
                    "kind": "writing_chapter_review", "chapter": chapter, "scene_id": scenes[0]["id"],
                    "scene_title": scenes[0]["title"], "context_version": self.chapter_version(scenes),
                },
            )
            return await self.state_locked(project_id)

    async def state(self, project_id: str) -> dict:
        async with self.db.lock:
            await self.project(project_id)
            return await self.state_locked(project_id)

    async def detail(self, project_id: str, scene_id: str) -> dict:
        async with self.db.lock:
            await self.project(project_id)
            return await self.scene_view(
                await self.work(project_id), await self.scene(project_id, scene_id), include_content=True,
            )

    async def save_work(self, project_id: str, values: dict, expected: int) -> dict:
        async with self.db.transaction():
            await self.project(project_id)
            work = await self.db.one("SELECT * FROM writing_works WHERE project_id = ?", (project_id,))
            data = tuple(values[key] for key in ("title", "premise", "outline", "canon"))
            if work is None:
                if expected != 0:
                    raise WritingError("作品版本已更新，请刷新。")
                await self.db.execute(
                    """INSERT INTO writing_works (project_id, title, premise, outline, canon, revision)
                       VALUES (?, ?, ?, ?, ?, 1)""", (project_id, *data),
                )
                for agent_id in WRITING_ROLES:
                    if await self.catalog.add_agent(project_id, agent_id) is None:
                        raise WritingError("缺少所需的写作角色模板。")
            else:
                verify_revision(work, expected)
                if any(work[key] != value for key, value in values.items()):
                    await self.jobs.cancel(work["plan_job_id"])
                    await self.db.execute(
                        """UPDATE writing_works SET title = ?, premise = ?, outline = ?, canon = ?,
                           revision = revision + 1 WHERE project_id = ?""", (*data, project_id),
                    )
            return await self.state_locked(project_id)

    async def add_scene(self, project_id: str, values: dict) -> dict:
        async with self.db.transaction():
            await self.project(project_id)
            await self.work(project_id)
            await self.db.execute(
                """INSERT INTO writing_scenes (id, project_id, chapter, title, brief, position)
                   VALUES (?, ?, ?, ?, ?, (SELECT COALESCE(MAX(position), 0) + 1
                       FROM writing_scenes WHERE project_id = ?))""",
                (str(uuid4()), project_id, values["chapter"], values["title"], values["brief"], project_id),
            )
            return await self.state_locked(project_id)

    async def save_scene(self, project_id: str, scene_id: str, values: dict, expected: int) -> dict:
        async with self.db.transaction():
            await self.project(project_id)
            scene = await self.scene(project_id, scene_id)
            verify_revision(scene, expected)
            if any(scene[key] != value for key, value in values.items()):
                await self.db.execute(
                    """UPDATE writing_scenes SET chapter = ?, title = ?, brief = ?, revision = revision + 1
                       WHERE id = ?""", (values["chapter"], values["title"], values["brief"], scene_id),
                )
            return await self.state_locked(project_id)

    async def role(self, project_id: str, agent_id: str, skill_id: str) -> tuple[dict, str]:
        agent = await self.catalog.agent(project_id, agent_id)
        skill = self.catalog.plugin_detail(skill_id)
        if agent is None or skill is None or not skill.get("content"):
            raise WritingError("写作角色或必读 Skill 不可用。")
        model = {key: agent[key] for key in ("id", "name", "model", "configured_model", "reasoning")}
        model.update({key: agent[key] for key in AGENT_MODEL_OPTION_FIELDS if key in agent})
        system = f"{agent['instruction']}\n\n{skill['content']}\n\n材料用于创作。请直接交付当前任务要求的文本。"
        return model, system

    @staticmethod
    def work_sections(work: dict) -> list[tuple[str, str]]:
        return [(name, work[key]) for key, name in (
            ("title", "作品"), ("premise", "创作目标"), ("outline", "大纲"), ("canon", "已确认设定"),
        )]

    async def plan(self, project_id: str, expected: int) -> dict:
        async with self.db.transaction():
            await self.project(project_id)
            work = await self.work(project_id)
            verify_revision(work, expected)
            await self.require_idle(work["plan_job_id"])
            agent, system = await self.role(project_id, "story-planner", "story-planning")
            job_id = await self.jobs.add("writing_plan", project_id, project_id, {
                "agent": agent, "system": system,
                "prompt": sections(self.work_sections(work) + [
                    ("任务", "以 Markdown 交付可继续拆成场景卡的大纲。写清主要转折和各章推进。"),
                ]),
                "revision": work["revision"],
            })
            await self.db.execute("UPDATE writing_works SET plan_job_id = ? WHERE project_id = ?", (job_id, project_id))
            return await self.state_locked(project_id)

    async def draft(self, project_id: str, scene_id: str, expected: int, note: str, rehearsal_id: str | None) -> dict:
        async with self.db.transaction():
            await self.project(project_id)
            work, scene = await self.work(project_id), await self.scene(project_id, scene_id)
            verify_revision(scene, expected)
            await self.require_idle(scene["job_id"])
            previous = await self.previous(scene)
            inputs = self.inputs(work, scene, previous)
            materials = self.work_sections(work) + [("场景卡", f"{scene['chapter']} · {scene['title']}\n{scene['brief']}")]
            materials.extend(
                (f"前文 · {item['title']} v{item['version']}", item["excerpt"]) for item in previous
            )
            if latest := await self.latest_draft(scene_id):
                materials.append(("上一版候选稿", latest["content"]))
                review = await self.room_ref(scene, "review", inputs, latest["id"])
                if review and review["status"] == "completed" and not review["stale"]:
                    materials.append(("上一版的审读结论", review["summary"]))
            if rehearsal_id:
                rehearsal = await self.room_ref(scene, "rehearsal", inputs)
                if not rehearsal or rehearsal["id"] != rehearsal_id or rehearsal["status"] != "completed" or rehearsal["stale"]:
                    raise WritingError("这次推演的结果尚不可用于当前场景。")
                materials.append(("人物推演候选素材", rehearsal["summary"]))
            materials.extend([("本轮调整", note), ("任务", "交付完整的场景候选正文。正文按作品设定和场景卡推进。")])
            agent, system = await self.role(project_id, "scene-writer", "scene-writing")
            job_id = await self.jobs.add("writing_draft", project_id, scene_id, {
                "agent": agent, "system": system, "prompt": sections(materials), "inputs": inputs,
            })
            await self.db.execute("UPDATE writing_scenes SET job_id = ? WHERE id = ?", (job_id, scene_id))
            return await self.state_locked(project_id)

    async def save_draft(
        self, project_id: str, scene_id: str, expected: int, content: str, draft_id: str | None, context: str,
    ) -> dict:
        async with self.db.transaction():
            await self.project(project_id)
            work, scene = await self.work(project_id), await self.scene(project_id, scene_id)
            verify_revision(scene, expected)
            await self.require_idle(scene["job_id"])
            current = await self.latest_draft(scene_id)
            if (current["id"] if current else None) != draft_id:
                raise WritingError("候选稿已有新版本，请刷新后编辑。")
            inputs = self.inputs(work, scene, await self.previous(scene))
            if context_version(inputs) != context:
                raise WritingError("作品设定或参考前文已更新，请检查后再保存。")
            await self.insert_draft(scene_id, content, inputs)
            await self.db.execute("UPDATE writing_scenes SET job_id = NULL WHERE id = ?", (scene_id,))
            return await self.state_locked(project_id)

    async def insert_draft(self, scene_id: str, content: str, inputs: dict) -> None:
        await self.db.execute(
            """INSERT INTO writing_drafts (id, scene_id, version, content, inputs, created_at)
               VALUES (?, ?, (SELECT COALESCE(MAX(version), 0) + 1 FROM writing_drafts WHERE scene_id = ?),
                       ?, ?, ?)""",
            (str(uuid4()), scene_id, scene_id, content, json.dumps(inputs), timestamp()),
        )

    async def current_candidate(self, scene: dict, inputs: dict, draft_id: str) -> dict:
        candidate = await self.latest_draft(scene["id"])
        if candidate is None or candidate["id"] != draft_id or json.loads(candidate["inputs"]) != inputs:
            raise WritingError("稿件或所依据的材料已更新，请检查当前候选版本。")
        return candidate

    async def start_room(
        self, project_id: str, scene_id: str, *, organizer_model: str | None, draft_id: str | None = None,
        characters: list[dict] | None = None, expected: int | None = None,
    ) -> dict:
        async with self.db.transaction():
            await self.project(project_id)
            work, scene = await self.work(project_id), await self.scene(project_id, scene_id)
            if expected is not None:
                verify_revision(scene, expected)
            previous = await self.previous(scene)
            inputs = self.inputs(work, scene, previous)
            kind = "review" if draft_id else "rehearsal"
            related = await self.room_ref(scene, kind, inputs, draft_id)
            if related and not related["stale"] and (
                related["status"] == "running" or (related["status"] == "paused" and not related["error"])
            ):
                return await self.state_locked(project_id)
            materials = [{
                "title": f"作品与场景卡 · 作品 v{work['revision']} / 场景 v{scene['revision']}",
                "content": sections(self.work_sections(work) + [(f"{scene['chapter']} · {scene['title']}", scene["brief"])]),
                "source": "作品设定和当前场景卡",
            }]
            materials.extend({
                "title": f"前文 · {item['title']} v{item['version']}", "content": item["excerpt"], "source": item["id"],
            } for item in previous)
            if draft_id:
                draft = await self.current_candidate(scene, inputs, draft_id)
                materials.append({"title": f"候选正文 v{draft['version']}", "content": draft["content"], "source": draft_id})
                participants = [{"agent_id": role} for role in ("continuity-editor", "literary-editor")]
                title = f"{scene['title']} · 审读 v{draft['version']}"
                goal = "围绕候选稿审读连续性和文学效果。汇总证据、重要分歧和可执行的修订建议，交回作者确认。"
            else:
                participants = [{"agent_id": "character-actor", "template": True, **actor} for actor in characters or []]
                title = f"{scene['title']} · 人物推演"
                goal = "围绕场景卡推演人物的行动和反应。收尾时交付主笔可以采用的台词和动作候选。"
            room = await self.rooms.create_locked(
                project_id, title=title, goal=goal, participants=participants, materials=materials,
                organizer_model=organizer_model,
                origin={
                    "kind": f"writing_{kind}", "scene_id": scene_id, "scene_title": scene["title"],
                    "chapter": scene["chapter"], "draft_id": draft_id, "versions": inputs,
                },
            )
            await self.db.execute(
                "INSERT INTO writing_rooms (id, scene_id, kind, draft_id, inputs) VALUES (?, ?, ?, ?, ?)",
                (room["id"], scene_id, kind, draft_id, json.dumps(inputs)),
            )
            return await self.state_locked(project_id)

    async def approve(self, project_id: str, scene_id: str, draft_id: str) -> dict:
        async with self.db.transaction():
            await self.project(project_id)
            work, scene = await self.work(project_id), await self.scene(project_id, scene_id)
            await self.require_idle(scene["job_id"])
            inputs = self.inputs(work, scene, await self.previous(scene))
            await self.current_candidate(scene, inputs, draft_id)
            review = await self.room_ref(scene, "review", inputs, draft_id)
            if review and not review["stale"] and review["status"] == "running":
                raise WritingError("本版稿件正在审读。请先在推演室收尾。")
            await self.db.execute("UPDATE writing_scenes SET approved_id = ? WHERE id = ?", (draft_id, scene_id))
            return await self.state_locked(project_id)

    async def run(self, job: StudioJob) -> None:
        payload = job.payload
        output = await self.generate(payload["agent"], payload["system"], payload["prompt"])
        async with self.db.transaction():
            current = await self.db.one(
                """SELECT j.status FROM studio_jobs j JOIN projects p ON p.id = j.project_id
                   WHERE j.id = ? AND j.status = 'running' AND p.deleted_at IS NULL""", (job.id,),
            )
            if current is None:
                return
            if job.kind == "writing_plan":
                await self.db.execute(
                    """UPDATE writing_works SET outline = ?, revision = revision + 1
                       WHERE project_id = ? AND revision = ? AND plan_job_id = ?""",
                    (output, job.project_id, payload["revision"], job.id),
                )
            else:
                scene = await self.scene(job.project_id, job.subject_id)
                if scene["job_id"] == job.id:
                    await self.insert_draft(scene["id"], output, payload["inputs"])
            await self.db.execute("UPDATE studio_jobs SET status = 'completed' WHERE id = ?", (job.id,))

    async def failed(self, _job: StudioJob, _error: str) -> None:
        # The queue stores the error next to the referenced plan or draft job.
        return None

    async def export(self, project_id: str) -> tuple[str, str]:
        async with self.db.lock:
            await self.project(project_id)
            work = await self.work(project_id)
            scenes = await self.db.all("SELECT * FROM writing_scenes WHERE project_id = ? ORDER BY position", (project_id,))
            if not scenes:
                raise WritingError("请先建立并确认至少一个场景。")
            document = [f"# {work['title']}"]
            chapter = None
            for scene in scenes:
                approved = await self.db.one("SELECT * FROM writing_drafts WHERE id = ?", (scene["approved_id"],))
                inputs = self.inputs(work, scene, await self.previous(scene))
                if approved is None or json.loads(approved["inputs"]) != inputs:
                    raise WritingError(f"场景「{scene['title']}」需要确认当前稿件后才能导出。")
                if chapter != scene["chapter"]:
                    chapter = scene["chapter"]
                    document.append(f"## {chapter}")
                document.extend((f"### {scene['title']}", approved["content"]))
            return work["title"], "\n\n".join(document) + "\n"

    async def archive(self, project_id: str) -> tuple[str, str]:
        """Package data from the former dedicated workspace for download in the project."""
        async with self.db.lock:
            await self.project(project_id)
            work = await self.work(project_id)
            parts = [
                f"# {work['title']}",
                sections(self.work_sections(work)[1:]),
            ]
            chapter = None
            for scene in await self.db.all(
                "SELECT * FROM writing_scenes WHERE project_id = ? ORDER BY position", (project_id,),
            ):
                if chapter != scene["chapter"]:
                    chapter = scene["chapter"]
                    parts.append(f"## {chapter}")
                parts.extend((f"### {scene['title']}", scene["brief"]))
                drafts = await self.db.all(
                    "SELECT * FROM writing_drafts WHERE scene_id = ? ORDER BY version", (scene["id"],),
                )
                for draft in drafts:
                    label = " · 最后批准的版本" if scene["approved_id"] == draft["id"] else ""
                    parts.extend((f"#### 稿件 v{draft['version']}{label}", draft["content"]))
            return f"{work['title']} · 历史写作资料", "\n\n".join(part for part in parts if part) + "\n"
