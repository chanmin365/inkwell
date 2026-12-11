"""컴포지션 루트: 객체 조립은 이 파일에서만 한다(원칙 3, 설계서 §8).

api·worker·테스트가 각자 build_container()를 한 번 부른다. 유스케이스는 생성자로만 의존성을 받는다.
"""
from __future__ import annotations

from inkwell.rolls.places import ListFolders, Places, PlaceDocument, SameTopic, UndoPlace

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from inkwell.adapters.blobstore import FileBlobStore, TempFiles
from inkwell.adapters.db import Database
from inkwell.adapters.parsers import Parsers
from inkwell.catalog.application import (
    Aliases, Annotate, ApplyOverride, CaptureItems, EditDocument, EditFreeMemo, GetDocument, GetSegment, ListDocuments, ListSegments,
    EmptyTrash, MoveToTrash, OpenOriginal, PurgeDocument, ReanalyzeDocument, ReclassifyLibrary, RestoreDocument, SetCardPosition,
)
from inkwell.extraction.application import JobQueue, StageRunner
from inkwell.folders.application import AddFolderFiles, BrowseFolder, CreateFolder, MergeCandidates, MergeIntoFolder, OpenFolderFile, UnfoldFolder
from inkwell.ops.application import AiControl, Health
from inkwell.posting.application import PortfolioEvidence, Postings, RecommendationSettings
from inkwell.query_input.application import QueryInputs
from inkwell.requests.application import RequestRuns, SavedRequests
from inkwell.rolls.application import CreatePurposeRoll, ListFrames, ListRolls, RenameRoll, SetMembership, TrashRoll, UntrashRoll
from inkwell.search.application import AnswerQuestion, SearchLibrary
from inkwell.shared.app import Deps, Settings
from inkwell.shared.kernel import SystemClock, UuidIds
from inkwell.versions.application import CompareVersions, DetachVersion, Graph, Relations, TrashVersion, VersionCandidates


@dataclass
class Container:
    deps: Deps
    capture: CaptureItems
    get_document: GetDocument
    list_documents: ListDocuments
    open_original: OpenOriginal
    get_segment: GetSegment
    list_segments: ListSegments
    trash: MoveToTrash
    restore: RestoreDocument
    purge: PurgeDocument
    create_folder: CreateFolder
    intake: Any
    trash_roll: TrashRoll
    untrash_roll: UntrashRoll
    add_folder_files: AddFolderFiles
    browse_folder: BrowseFolder
    open_folder_file: OpenFolderFile
    merge_candidates: MergeCandidates
    merge_folder: MergeIntoFolder
    unfold_folder: UnfoldFolder
    edit_document: EditDocument
    override: ApplyOverride
    annotate: Annotate
    free_memo: EditFreeMemo
    aliases: Aliases
    queue: JobQueue
    stages: StageRunner
    list_rolls: ListRolls
    list_frames: ListFrames
    rename_roll: RenameRoll
    set_membership: SetMembership
    create_roll: CreatePurposeRoll
    search: SearchLibrary
    answers: AnswerQuestion
    query_inputs: QueryInputs
    version_candidates: VersionCandidates
    detach: DetachVersion
    trash_version: TrashVersion
    compare: CompareVersions
    graph: Graph
    relations: Relations
    postings: Postings
    rec_settings: RecommendationSettings
    portfolio: PortfolioEvidence
    runs: RequestRuns
    saved: SavedRequests
    ai_control: AiControl
    health: Health
    reanalyze: ReanalyzeDocument
    reclassify_all: ReclassifyLibrary
    card_position: SetCardPosition
    empty_trash: EmptyTrash
    places: Any = None
    place: Any = None
    undo_place: Any = None
    same_topic: Any = None
    list_folders: Any = None
    semantic: Any = None  # 의미 색인 배경 재생성·검증 후 전환(search.semantic_index)
    jobrecs: Any = None  # 내 프로젝트에 맞는 공고(posting.job_recs, R15)


def build_container(d: Deps) -> Container:
    capture = CaptureItems(d)
    search = SearchLibrary(d)
    postings = Postings(d, capture)
    queue = JobQueue(d)
    purge = PurgeDocument(d)
    runs, saved = RequestRuns(d, search, postings), SavedRequests(d)
    from inkwell.posting.intake import PostingIntake
    intake = PostingIntake(d, postings)
    runs.saved = saved  # ‘AI에게 요청’의 버튼 저장 단계가 쓴다
    return Container(
        deps=d, capture=capture, get_document=GetDocument(d), list_documents=ListDocuments(d), open_original=OpenOriginal(d),
        get_segment=GetSegment(d), list_segments=ListSegments(d), trash=MoveToTrash(d), restore=RestoreDocument(d), purge=purge,
        edit_document=EditDocument(d), override=ApplyOverride(d), annotate=Annotate(d), free_memo=EditFreeMemo(d), aliases=Aliases(d),
        queue=queue, stages=StageRunner(d, queue), list_rolls=ListRolls(d), list_frames=ListFrames(d), rename_roll=RenameRoll(d),
        set_membership=SetMembership(d), create_roll=CreatePurposeRoll(d), search=search, answers=AnswerQuestion(d, search),
        query_inputs=QueryInputs(d, capture), version_candidates=VersionCandidates(d), detach=DetachVersion(d), trash_version=TrashVersion(d), compare=CompareVersions(d),
        graph=Graph(d), relations=Relations(d), postings=postings, rec_settings=RecommendationSettings(d), portfolio=PortfolioEvidence(d),
        runs=runs, saved=saved, ai_control=AiControl(d), health=Health(d), reanalyze=ReanalyzeDocument(d), reclassify_all=ReclassifyLibrary(d), card_position=SetCardPosition(d), empty_trash=EmptyTrash(d, purge),
        create_folder=CreateFolder(d), trash_roll=TrashRoll(d), untrash_roll=UntrashRoll(d), add_folder_files=AddFolderFiles(d), browse_folder=BrowseFolder(d), open_folder_file=OpenFolderFile(d),
        intake=intake, merge_candidates=MergeCandidates(d), merge_folder=MergeIntoFolder(d), unfold_folder=UnfoldFolder(d),
        places=Places(d), place=PlaceDocument(d), undo_place=UndoPlace(d), same_topic=SameTopic(d), list_folders=ListFolders(d),
        semantic=_semantic_index_cls()(d), jobrecs=_jobrecs_cls()(d),
    )


def _jobrecs_cls() -> Any:
    from inkwell.posting.job_recs import JobRecs
    return JobRecs


def _semantic_index_cls() -> Any:
    from inkwell.search.semantic_index import SemanticIndex
    return SemanticIndex


def settings_from_env() -> Settings:
    """설정은 루트에서 한 번 읽어 값으로 넘긴다. 유스케이스는 환경 변수를 읽지 않는다."""
    hosts = tuple(h.strip() for h in os.environ.get("INKWELL_ALLOWED_HOSTS", "localhost,127.0.0.1,web,api").split(",") if h.strip())
    return Settings(
        data_dir=os.environ.get("INKWELL_DATA", "/data"), max_upload_mb=int(os.environ.get("INKWELL_MAX_UPLOAD_MB", "200")),
        timezone=os.environ.get("INKWELL_TZ", "Asia/Seoul"), allowed_hosts=hosts, worker_id=os.environ.get("HOSTNAME", "worker"),
    )


def production_deps(settings: Settings | None = None) -> Deps:
    """api·worker 시작 시 1회. 실제 SQLite·원본 볼륨·gpt-oss(OpenAI 호환)·tesseract를 연결한다."""
    from inkwell.adapters.ai.local_ai import OpenAiCompatAi
    from inkwell.adapters.visual_fetch import SafeFetcher

    s = settings or settings_from_env()
    root = Path(s.data_dir)
    temp_root = Path(os.environ.get("INKWELL_TEMP", str(root / "temp")))
    (root / "originals").mkdir(parents=True, exist_ok=True)
    temp_root.mkdir(parents=True, exist_ok=True)
    db = Database(str(root / "inkwell.db"), "0")
    tempdb = Database(str(temp_root / "temp.db"), "temp_")
    db.migrate()
    tempdb.migrate()
    ai = OpenAiCompatAi(
        base_url=os.environ.get("AI_BASE_URL", "http://host.docker.internal:11434/v1"),
        chat_model=os.environ.get("AI_CHAT_MODEL", "gpt-oss:20b"), embed_model=os.environ.get("AI_EMBED_MODEL", "bge-m3"),
    )
    from inkwell.adapters.renderer import PageRenderer

    from inkwell.adapters.ai.chatgpt import ChatGptAuth, ChatGptService, TokenStore

    from inkwell.adapters.embedder import LocalEmbedder
    from inkwell.ai_routing import ModeAi

    cloud = ChatGptService(ChatGptAuth(TokenStore(os.environ.get("INKWELL_SECRETS", "/secrets"))))  # 토큰은 data 볼륨(백업 대상) 밖
    # 모드 전환기: chatgpt 모드면 GPT 판단 전부 구독 모델, local 모드면 Ollama. 임베딩은 늘 Docker 안 ONNX(embed 서비스)
    mode_ai = ModeAi(db, ai, cloud)
    return Deps(db, tempdb, FileBlobStore(root / "originals", s.max_upload_mb * 1024 * 1024), TempFiles(temp_root / "files"), mode_ai,
                SystemClock(), UuidIds(), SafeFetcher(), Parsers(), s, renderer=PageRenderer(), cloud=cloud,
                embedder=LocalEmbedder(os.environ.get("INKWELL_EMBED_URL", "http://embed:8100")))


def test_deps(tmp: str | Path, ai: Any = None, clock: Any = None, ocr: Any = None, fetcher: Any = None, renderer: Any = None, cloud: Any = None) -> Deps:
    """tests/support에서만 사용: 임시 폴더의 실제 SQLite + 페이크 AI·시계·ID."""
    from inkwell.adapters.ai.local_ai import ScriptedAi
    from inkwell.adapters.visual_fetch import OfflineFetcher
    from inkwell.shared.kernel import FixedClock, SequentialIds

    root = Path(tmp)
    db = Database(str(root / "inkwell.db"), "0")
    tempdb = Database(str(root / "temp.db"), "temp_")
    db.migrate()
    tempdb.migrate()
    s = Settings(data_dir=str(root))
    return Deps(db, tempdb, FileBlobStore(root / "originals"), TempFiles(root / "tempfiles"), ai or ScriptedAi(), clock or FixedClock(), SequentialIds(),
                fetcher or OfflineFetcher(), Parsers(ocr), s, renderer=renderer, cloud=cloud)
