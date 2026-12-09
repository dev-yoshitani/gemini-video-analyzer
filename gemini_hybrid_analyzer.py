"""ローカル候補抽出とGemini解析を組み合わせ、解析結果PDFを生成する。"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import wave
from pathlib import Path
from typing import Any, Sequence


STATE_FILENAME = ".analysis_state.json"
STATE_VERSION = 1


_JAPANESE_TEXT_PATTERN = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")


def _pdf_source_name(source: Path | str, language: str) -> str:
    """Avoid carrying a Japanese source filename into an English PDF."""
    source = Path(source)
    if language == "en" and _JAPANESE_TEXT_PATTERN.search(source.name):
        return f"Input Video{source.suffix.lower()}"
    return source.name


def _application_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _pending_jobs_dir() -> Path:
    return _application_root() / "output" / "pending_analyses"


def _write_json_atomic(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _publish_pdf(create_pdf, pdf_path: Path, **kwargs) -> None:
    """Finish a PDF in a temporary file before replacing the final report."""
    descriptor, name = tempfile.mkstemp(prefix=".report-", suffix=".pdf", dir=pdf_path.parent)
    os.close(descriptor)
    temporary = Path(name)
    try:
        generated = create_pdf(output_filepath=os.fspath(temporary), **kwargs)
        if not generated or Path(generated).resolve() != temporary.resolve():
            raise ValueError("PDF generation returned a different file type")
        # Detect empty/truncated output without adding a runtime PDF-reader dependency.
        with temporary.open("rb") as report:
            header = report.read(5)
            report.seek(max(0, temporary.stat().st_size - 1024))
            trailer = report.read()
        if header != b"%PDF-" or not trailer.rstrip().endswith(b"%%EOF"):
            raise ValueError("PDF output is missing its header or completion marker")
        os.replace(temporary, pdf_path)
    except Exception as exc:
        raise RuntimeError(
            "The PDF could not be completed. Analysis data was retained; resume to retry."
            if kwargs.get("language") == "en"
            else "PDFを正常に保存できませんでした。解析データを保持しました。途中から再開してください。"
        ) from exc
    finally:
        temporary.unlink(missing_ok=True)
        temporary.with_suffix(".txt").unlink(missing_ok=True)


def _cleanup_completed_analysis(
    destination: Path,
    pdf_path: Path,
    *generated_paths: Path | None,
    language: str = "ja",
) -> None:
    """正常終了後、PDF以外の解析用中間ファイルを削除する。"""
    destination = destination.resolve()
    pdf_path = pdf_path.resolve()
    cleanup_targets = [
        destination / "抽出シーン",
        destination / "Extracted Scenes",
        destination / "重要シーン画像",
        destination / "Key Scene Images",
        destination / "解析用音声.wav",
        destination / "Analysis Audio.wav",
        destination / STATE_FILENAME,
        *generated_paths,
    ]
    for target in cleanup_targets:
        if target is None:
            continue
        resolved = Path(target).resolve()
        if resolved == pdf_path:
            continue
        try:
            resolved.relative_to(destination)
        except ValueError:
            # ユーザーが指定した元動画・別録音音声など、出力先の外は削除しない。
            continue
        try:
            if resolved.is_dir():
                shutil.rmtree(resolved)
            elif resolved.exists():
                resolved.unlink()
        except OSError as exc:
            print(
                f"  Note: could not delete an intermediate file: {resolved.name} ({exc})"
                if language == "en"
                else f"  注意: 中間ファイルを削除できませんでした: {resolved.name} ({exc})"
            )


def _job_marker_path(destination: Path) -> Path:
    digest = hashlib.sha256(os.fspath(destination).encode("utf-8")).hexdigest()[:20]
    return _pending_jobs_dir() / f"{digest}.json"


def _register_pending_job(state_path: Path, state: dict[str, Any]) -> None:
    marker = _job_marker_path(state_path.parent)
    _write_json_atomic(marker, {
        "state_path": os.fspath(state_path),
        "source": state["source"]["path"],
        "created_at": state["created_at"],
        "current_stage": state.get("current_stage", "準備中"),
    })


def _remove_pending_job(destination: Path) -> None:
    marker = _job_marker_path(destination)
    try:
        marker.unlink()
    except FileNotFoundError:
        pass


def list_pending_analyses() -> list[dict[str, Any]]:
    """ランチャーに表示できる未完了の高精度解析一覧を返す。"""
    jobs = []
    directory = _pending_jobs_dir()
    if not directory.is_dir():
        return jobs
    for marker in directory.glob("*.json"):
        try:
            job = _read_json(marker)
            state_path = Path(job["state_path"])
            if not state_path.is_file():
                continue
            state = _read_json(state_path)
            if state.get("status") == "complete":
                continue
            jobs.append({
                **job,
                "current_stage": state.get("current_stage", job.get("current_stage", "不明")),
                "completed_stages": state.get("completed_stages", []),
            })
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return sorted(jobs, key=lambda item: item.get("created_at", ""), reverse=True)


def _source_identity(source: Path) -> dict[str, Any]:
    stat = source.stat()
    return {
        "path": os.fspath(source),
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
    }


def _validate_source_identity(source: Path, identity: dict[str, Any], language: str = "ja") -> None:
    current = _source_identity(source)
    if current["size"] != identity.get("size") or current["mtime_ns"] != identity.get("mtime_ns"):
        raise RuntimeError(
            "The source media changed after analysis began, so it cannot be resumed safely."
            if language == "en"
            else "元ファイルが解析開始後に変更されたため、安全に再開できません。"
        )


def _set_stage(
    state_path: Path,
    state: dict[str, Any],
    stage: str,
    *,
    completed: bool = False,
    artifact: str | os.PathLike[str] | None = None,
) -> None:
    state["current_stage"] = stage
    from workflow_control import checkpoint, notify
    checkpoint()
    notify(kind="stage", stage=stage)
    state["status"] = "in_progress"
    if completed and stage not in state["completed_stages"]:
        state["completed_stages"].append(stage)
    if artifact is not None:
        state.setdefault("artifacts", {})[stage] = os.fspath(artifact)
    state["updated_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    _write_json_atomic(state_path, state)
    _register_pending_job(state_path, state)


def _artifact_for(
    state: dict[str, Any],
    stage: str,
    *,
    must_exist: bool = True,
) -> Path | None:
    value = state.get("artifacts", {}).get(stage)
    if not value:
        return None
    path = Path(value)
    if must_exist and not path.is_file():
        return None
    return path


def _show_cloud_consent_dialog(language: str) -> bool | None:
    """Windowsでは、ドラッグ&ドロップ起動でも操作できる確認ダイアログを表示する。"""
    if sys.platform != "win32":
        return None
    try:
        import ctypes

        if language == "en":
            title = "Gemini upload confirmation"
            message = (
                "The complete source video will stay on this PC.\n\n"
                "The Gemini API will receive extracted audio, locally selected "
                "scene-candidate images, and derived text (up to the first 5,000 "
                "characters of the transcript for title generation, plus transcript "
                "and previous-scene summary context for frame analysis).\n\n"
                "Do you agree and want to start the analysis?"
            )
        else:
            title = "Gemini送信の確認"
            message = (
                "元動画全体はこのPCに残ります。\n\n"
                "Gemini APIへ送信するのは、PC内で取り出した音声、選んだシーン候補画像、"
                "および派生テキスト（タイトル生成用の文字起こし先頭5,000文字、画像解析の"
                "文脈用文字起こし・直前場面の要約）です。\n\n"
                "同意して解析を開始しますか？"
            )
        result = ctypes.windll.user32.MessageBoxW(
            None,
            message,
            title,
            0x00000004 | 0x00000030 | 0x00000100,
        )
        return result == 6  # IDYES
    except Exception:
        return None


def _ask_cloud_consent(language: str = "ja", *, audio_only: bool = False) -> bool:
    import workflow_control
    if workflow_control.active is not None:
        return workflow_control.active.confirm(language=language, audio_only=audio_only)
    english = language == "en"
    print("\n" + "=" * 64)
    print("  High-Accuracy AI Analysis (Gemini)" if english else "  高精度AI解析モード（Gemini）")
    print("=" * 64)
    if audio_only:
        print(
            "  PC audio and up to the first 5,000 characters of the transcript (for title generation) are sent to Gemini; "
            "no images are captured or uploaded. API charges may apply."
            if english
            else "  PC音声と、タイトル生成用の文字起こしテキスト（先頭5,000文字）をGeminiへ送信します。"
                 "画像の取得・送信は行いません。API料金が発生する場合があります。"
        )
    elif english:
        print("  The complete source video is not uploaded.")
        print("  The following items are sent to the Gemini API:")
        print("  - Audio extracted locally from the video or recorded on this PC")
        print("  - Locally selected scene-candidate images")
        print("  - Derived text: up to the first 5,000 characters of the transcript (for title generation) and transcript/previous-scene summary context (for frame analysis)")
        print("  Temporary audio uploaded to Gemini is deleted after transcription.")
    else:
        print("  元動画全体は送信しません。")
        print("  次のデータをGemini APIへ送信します:")
        print("  ・動画からPC内で取り出した音声")
        print("  ・PC内で絞り込んだシーン候補画像")
        print("  ・派生テキスト（タイトル生成用の文字起こし先頭5,000文字、および画像解析の文脈に使う文字起こし・直前場面の要約）")
        print("  Gemini上の一時音声ファイルは文字起こし後に削除します。")

    # Start_EN.bat へのドラッグ&ドロップ時は、cmdの標準入力にフォーカスが
    # 当たらない環境があるため、WindowsのYes/Noダイアログを優先する。
    if english and not audio_only:
        dialog_result = _show_cloud_consent_dialog(language)
        if dialog_result is not None:
            return dialog_result
    try:
        answer = input(
            "\nDo you agree and want to start high-accuracy analysis? [y/N]: "
            if english
            else "\n上記に同意して高精度解析を開始しますか？ [y/N]: "
        ).strip().lower()
    except (EOFError, KeyboardInterrupt):
        return False
    return answer == "y"


def _get_api_key(language: str = "ja") -> str:
    import audio_transcriber

    english = language == "en"
    key = os.environ.get("GEMINI_API_KEY", audio_transcriber.API_KEY).strip()
    if key:
        return key
    if not sys.stdin.isatty():
        raise RuntimeError("GEMINI_API_KEY is not configured." if english else "GEMINI_API_KEYが設定されていません。")
    print("\nGemini API key is not configured." if english else "\nGemini APIキーが設定されていません。")
    print("Get one at: https://aistudio.google.com/apikey" if english else "取得先: https://aistudio.google.com/apikey")
    key = input("Paste the API key and press Enter: " if english else "APIキーを貼り付けてEnterを押してください: ").strip()
    if not key:
        raise RuntimeError("No API key was entered." if english else "APIキーが入力されませんでした。")
    audio_transcriber.save_api_key_to_env(key)
    print("The API key was saved to this PC's .env file." if english else "APIキーをこのPCの.envファイルへ保存しました。")
    return key


def extract_audio_locally(video_path: Path, output_path: Path, language: str = "ja") -> Path:
    """PyAVで動画の音声だけを16kHzモノラルWAVへ変換する。"""
    try:
        import av
    except ImportError as exc:
        raise RuntimeError(
            "PyAV is required to extract audio from video. Install requirements-local.txt."
            if language == "en"
            else "動画音声の抽出にPyAVが必要です。requirements-local.txtを導入してください。"
        ) from exc

    output_path.parent.mkdir(parents=True, exist_ok=True)
    container = av.open(os.fspath(video_path))
    try:
        stream = next((item for item in container.streams if item.type == "audio"), None)
        if stream is None:
            raise RuntimeError("The video has no audio track." if language == "en" else "動画に音声トラックがありません。")
        resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
        bytes_written = 0
        with wave.open(os.fspath(output_path), "wb") as destination:
            destination.setnchannels(1)
            destination.setsampwidth(2)
            destination.setframerate(16000)
            for frame in container.decode(stream):
                from workflow_control import checkpoint
                checkpoint()
                for converted in resampler.resample(frame):
                    data = converted.to_ndarray().tobytes()
                    destination.writeframesraw(data)
                    bytes_written += len(data)
            for converted in resampler.resample(None):
                data = converted.to_ndarray().tobytes()
                destination.writeframesraw(data)
                bytes_written += len(data)
    finally:
        container.close()

    if bytes_written == 0:
        raise RuntimeError("Could not read audio from the video." if language == "en" else "動画の音声を読み取れませんでした。")
    return output_path


def _limit_candidates(scenes: Sequence[Any], maximum: int) -> list[Any]:
    from timeline_analysis import balanced_candidates
    return balanced_candidates(scenes, maximum)


def _frames_from_scenes(scenes: Sequence[Any], output_dir: Path) -> list[dict[str, Any]]:
    frames = []
    for scene in scenes:
        path = output_dir / scene.image
        frames.append({
            "path": os.fspath(path),
            "filename": path.name,
            "timestamp_sec": scene.timestamp_sec,
            "timestamp_str": scene.timestamp,
        })
    return frames


def _safe_filename(value: str, fallback: str = "AI動画解析レポート") -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "", value).strip(" .")
    return cleaned[:80] or fallback


def _write_analysis_json(path: Path, source: Path, slides: Sequence[dict[str, Any]]) -> None:
    serializable = []
    for index, slide in enumerate(slides, 1):
        serializable.append({
            "index": index,
            "timestamp_sec": slide.get("timestamp_sec"),
            "timestamp": slide.get("timestamp_str"),
            "image": slide.get("saved_filename") or slide.get("filename"),
            "analysis": slide.get("analysis", {}),
        })
    payload = {
        "created_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "source": source.name,
        "raw_video_uploaded": False,
        "audio_uploaded": True,
        "candidate_images_uploaded": True,
        "slides": serializable,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def analyze_with_gemini(
    video_path: str | os.PathLike[str],
    *,
    audio_path: str | os.PathLike[str] | None = None,
    output_dir: str | os.PathLike[str] | None = None,
    require_consent: bool = True,
    max_candidates: int = 30,
    max_key_slides: int = 20,
    language: str = "ja",
    max_audio_minutes: int = 120,
) -> dict[str, Any]:
    from timeline_analysis import transcribe_whole
    from workflow_control import checkpoint, notify
    from audio_transcriber import (
        GEMINI_MODEL,
        create_pdf,
        generate_title_from_text,
        transcribe_with_gemini,
    )
    from key_slide_extractor import KeySlideExtractor
    from local_video_analyzer import deduplicate_image_candidates, extract_scenes

    language = "en" if language == "en" else "ja"
    english = language == "en"
    if not 1 <= max_candidates <= 300 or not 1 <= max_audio_minutes <= 1440:
        raise ValueError("Invalid analysis limits / 解析量の上限が不正です")
    source = Path(video_path).expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError(f"Video not found: {source}" if english else f"動画が見つかりません: {source}")
    if require_consent and not _ask_cloud_consent(language):
        raise RuntimeError("High-accuracy AI analysis was cancelled." if english else "高精度AI解析をキャンセルしました。")

    if output_dir is None:
        stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        destination = source.parent / (
            f"{source.stem}_Analysis_Results_{stamp}"
            if english
            else f"{source.stem}_解析結果_{stamp}"
        )
    else:
        destination = Path(output_dir).expanduser().resolve()
    destination.mkdir(parents=True, exist_ok=True)
    state_path = destination / STATE_FILENAME
    resumed = state_path.is_file()
    if resumed:
        try:
            state = _read_json(state_path)
        except (OSError, ValueError, TypeError) as exc:
            raise RuntimeError("Could not read resume data." if english else "再開データを読み取れませんでした。") from exc
        state_language = state.get("options", {}).get("language")
        if state_language in {"ja", "en"}:
            language = state_language
            english = language == "en"
        if state.get("version") != STATE_VERSION:
            raise RuntimeError("Resume-data format does not match this version." if english else "再開データの形式が異なるため再開できません。")
        if state.get("status") == "complete":
            raise RuntimeError("This analysis has already completed." if english else "この解析はすでに完了しています。")
        _validate_source_identity(source, state["source"], language)
        state["options"].update(max_candidates=max_candidates, max_key_slides=max_key_slides,
                                max_audio_minutes=max_audio_minutes)
        print(
            "\nFound an unfinished analysis. Reusing completed work and continuing."
            if english
            else "\n未完了の解析を検出しました。完了済みの処理を再利用して続行します。"
        )
    else:
        now = dt.datetime.now().astimezone().isoformat(timespec="seconds")
        state = {
            "version": STATE_VERSION,
            "status": "in_progress",
            "created_at": now,
            "updated_at": now,
            "source": _source_identity(source),
            "audio_path": (
                os.fspath(Path(audio_path).expanduser().resolve()) if audio_path else None
            ),
            "options": {
                "max_candidates": max_candidates,
                "max_key_slides": max_key_slides,
                "language": language,
                "max_audio_minutes": max_audio_minutes,
            },
            "current_stage": "準備中",
            "completed_stages": [],
            "artifacts": {},
        }
        _write_json_atomic(state_path, state)
        _register_pending_job(state_path, state)

    try:
        checkpoint()
        api_key = _get_api_key(language)

        candidates_path = _artifact_for(state, "シーン候補抽出")
        if candidates_path is not None and "シーン候補抽出" in state["completed_stages"]:
            print("\n[1/5] Reusing saved scene candidates." if english else "\n[1/5] 保存済みのシーン候補を再利用します。")
            candidate_data = _read_json(candidates_path)
            video_metadata = candidate_data["video"]
            frames = []
            for scene in candidate_data["scenes"]:
                image_path = destination / scene["image"]
                if not image_path.is_file():
                    raise RuntimeError(
                        f"A scene image needed to resume is missing: {image_path.name}"
                        if english
                        else f"再開用のシーン画像が見つかりません: {image_path.name}"
                    )
                frames.append({
                    "path": os.fspath(image_path),
                    "filename": image_path.name,
                    "timestamp_sec": scene["timestamp_sec"],
                    "timestamp_str": scene["timestamp"],
                    "speech_anchor": scene.get("speech_anchor", False),
                })
            if len(frames) > max_candidates:
                from types import SimpleNamespace
                ranked = [SimpleNamespace(timestamp_sec=frame["timestamp_sec"], change_score=1,
                                          frame=frame) for frame in frames]
                frames = [item.frame for item in _limit_candidates(ranked, max_candidates)]
        else:
            _set_stage(state_path, state, "シーン候補抽出")
            print("\n[1/5] Extracting scene candidates locally..." if english else "\n[1/5] PC内でシーン候補を抽出中...")
            scenes, video_metadata = extract_scenes(
                source,
                destination / ("Extracted Scenes" if english else "抽出シーン"),
                scan_fps=4.0,
                scene_threshold=0.16,
                duplicate_threshold=0.0,
                min_scene_duration=0.6,
                language=language,
            )
            scenes = _limit_candidates(scenes, max_candidates - min(10, max_candidates // 3))
            frames = _frames_from_scenes(scenes, destination)
            candidates_path = destination / ("Scene_Candidates.json" if english else "シーン候補一覧.json")
            _write_json_atomic(candidates_path, {
                "video": video_metadata,
                "scenes": [scene.to_dict() for scene in scenes],
            })
            _set_stage(
                state_path,
                state,
                "シーン候補抽出",
                completed=True,
                artifact=candidates_path,
            )
        # Exact-duplicate-only prefilter: tiny numeric changes must reach the model.
        if any(frame.get("speech_anchor") for frame in frames):
            similar_content_removed = 0
        else:
            frames, similar_content_removed = deduplicate_image_candidates(frames, duplicate_threshold=0.0)
        if similar_content_removed:
            if english:
                print(f"  Removed {similar_content_removed} visually similar candidates locally.")
            else:
                print(
                    f"  解析前の類似内容除外: {similar_content_removed}枚 "
                    f"（PC内で自動判定）"
                )
        print(
            f"  Candidate images sent to Gemini: {len(frames)}"
            if english
            else f"  Geminiへ送る候補画像: {len(frames)}枚"
        )

        provided_audio = audio_path or state.get("audio_path")
        generated_prepared_audio: Path | None = None
        prepared_audio = _artifact_for(state, "音声準備")
        if prepared_audio is not None and "音声準備" in state["completed_stages"]:
            if state.get("audio_identity"):
                current = _source_identity(prepared_audio)
                if current != state["audio_identity"]:
                    raise RuntimeError("録音音声が変更されています。新規解析してください / Recorded audio changed; start a new analysis")
            print("\n[2/5] Reusing saved audio." if english else "\n[2/5] 保存済みの音声を再利用します。")
            if (
                provided_audio is None
                and prepared_audio.resolve() == (
                    destination / ("Analysis Audio.wav" if english else "解析用音声.wav")
                ).resolve()
            ):
                generated_prepared_audio = prepared_audio
        else:
            _set_stage(state_path, state, "音声準備")
            print("\n[2/5] Preparing audio locally..." if english else "\n[2/5] PC内で音声を準備中...")
            if provided_audio is not None:
                prepared_audio = Path(provided_audio).expanduser().resolve()
                if not prepared_audio.is_file():
                    raise FileNotFoundError(
                        f"Recorded audio not found: {prepared_audio}"
                        if english
                        else f"録音音声が見つかりません: {prepared_audio}"
                    )
            else:
                prepared_audio = extract_audio_locally(
                    source,
                    destination / ("Analysis Audio.wav" if english else "解析用音声.wav"),
                    language=language,
                )
                generated_prepared_audio = prepared_audio
            state["audio_identity"] = _source_identity(prepared_audio)
            _set_stage(
                state_path,
                state,
                "音声準備",
                completed=True,
                artifact=prepared_audio,
            )

        checkpoint()
        with wave.open(os.fspath(prepared_audio), "rb") as audio_info:
            audio_duration = audio_info.getnframes() / audio_info.getframerate()
        if audio_duration > max_audio_minutes * 60:
            raise ValueError("音声時間が設定した上限を超えています / Audio exceeds the configured limit")
        notify(kind="plan", images=len(frames), audio_minutes=round(audio_duration / 60, 2))
        timeline_path = destination / "Transcript_Timeline.json"
        chunks_dir = destination / "Transcript_Chunks"
        timeline = []
        transcript_path = _artifact_for(state, "文字起こし")
        if transcript_path is not None and "文字起こし" in state["completed_stages"]:
            print("\n[3/5] Reusing saved transcript." if english else "\n[3/5] 保存済みの文字起こしを再利用します。")
            transcript = transcript_path.read_text(encoding="utf-8").strip()
            if timeline_path.exists():
                timeline = _read_json(timeline_path)
        else:
            _set_stage(state_path, state, "文字起こし")
            print("\n[3/5] Creating a high-accuracy English transcript with Gemini..." if english else "\n[3/5] Geminiで高精度文字起こし中...")
            transcript, timeline = transcribe_whole(
                prepared_audio, api_key, transcribe_with_gemini,
                language=language, max_audio_minutes=max_audio_minutes,
            )
            transcript = (transcript or "").strip()
            if not transcript:
                raise RuntimeError("Gemini returned an empty transcript." if english else "Geminiの文字起こし結果が空でした。")
            transcript_path = destination / ("Transcript.txt" if english else "文字起こし.txt")
            transcript_path.write_text(transcript + "\n", encoding="utf-8")
            _write_json_atomic(timeline_path, timeline)
            _set_stage(
                state_path,
                state,
                "文字起こし",
                completed=True,
                artifact=transcript_path,
            )

        from timeline_analysis import add_speech_candidates
        if timeline:
            frames = add_speech_candidates(source, frames, timeline, max_candidates,
                                          destination / ("Extracted Scenes" if english else "抽出シーン"))
            _write_json_atomic(candidates_path, {"video": video_metadata, "scenes": [
                {"image": os.fspath(Path(frame["path"]).relative_to(destination)),
                 "timestamp_sec": frame["timestamp_sec"], "timestamp": frame["timestamp_str"],
                 "speech_anchor": frame.get("speech_anchor", False)} for frame in frames]})
        print(
            "\n[4/5] Analyzing candidate-image importance and content with Gemini..."
            if english
            else "\n[4/5] Geminiで候補画像の重要度と内容を解析中..."
        )
        extractor = KeySlideExtractor(
            api_key=api_key,
            model=GEMINI_MODEL,
            max_key_slides=max_key_slides,
            importance_threshold=45,
            output_dir=os.fspath(destination),
            language=language,
        )
        extractor.transcript_segments = timeline
        frame_analysis_path = _artifact_for(
            state, "画像解析", must_exist=False
        ) or (destination / ("Frame_Analysis_Progress.json" if english else "画像解析の途中結果.json"))
        if frame_analysis_path.is_file():
            saved_frames = _read_json(frame_analysis_path)
            saved_by_name = {item["filename"]: item for item in saved_frames}
            for frame in frames:
                saved = saved_by_name.get(frame["filename"])
                if saved and saved.get("analysis"):
                    frame["analysis"] = saved["analysis"]

        def save_frame_progress(_analyzed: Sequence[dict[str, Any]]) -> None:
            _write_json_atomic(frame_analysis_path, frames)
            _set_stage(
                state_path,
                state,
                "画像解析",
                artifact=frame_analysis_path,
            )

        # Always validate cached results, including jobs saved by earlier versions.
        # The extractor reuses valid frames and retries failed analysis/translation only.
        _set_stage(state_path, state, "画像解析", artifact=frame_analysis_path)
        frames = extractor.analyze_all_frames(
            frames,
            transcript_text=transcript,
            progress_callback=save_frame_progress,
            skip_analyzed=True,
        )
        _write_json_atomic(frame_analysis_path, frames)
        _set_stage(
            state_path,
            state,
            "画像解析",
            completed=True,
            artifact=frame_analysis_path,
        )

        frames = extractor.deduplicate_frames(frames)
        key_slides = extractor.select_key_slides(frames)

        _set_stage(state_path, state, "PDF生成")
        print(
            "\n[5/5] Combining image analysis and transcript into an English PDF..."
            if english
            else "\n[5/5] 画像解析結果と文字起こしをPDFへ統合中..."
        )
        if state.get("title"):
            title = state["title"]
        else:
            title = _safe_filename(
                generate_title_from_text(transcript, api_key, language=language)
                or ("Video Analysis Report" if english else "AI動画解析レポート"),
                fallback="Video Analysis Report" if english else "AI動画解析レポート",
            )
            state["title"] = title
            _set_stage(state_path, state, "PDF生成")
        pdf_path = destination / (
            f"{title}_Analysis_Report.pdf" if english else f"{title}_解析レポート.pdf"
        )
        _publish_pdf(
            create_pdf,
            pdf_path,
            full_text=transcript,
            timestamped_text="",
            audio_filename=_pdf_source_name(source, language),
            key_slides=key_slides,
            document_title=title,
            language=language,
        )
        _set_stage(
            state_path,
            state,
            "PDF生成",
            completed=True,
            artifact=pdf_path,
        )

        result = {
            "success": True,
            "resumed": resumed,
            "output_dir": os.fspath(destination),
            "pdf": os.fspath(pdf_path),
            "markdown": None,
            "analysis_json": None,
            "transcript_chars": len(transcript),
            "candidate_count": len(frames),
            "key_slide_count": len(key_slides),
            "video": video_metadata,
        }
        state["status"] = "complete"
        state["current_stage"] = "complete" if english else "完了"
        state["result"] = result
        state["updated_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
        state.pop("last_error", None)
        _write_json_atomic(state_path, state)
        _remove_pending_job(destination)
        _cleanup_completed_analysis(
            destination,
            pdf_path,
            candidates_path,
            generated_prepared_audio,
            transcript_path,
            frame_analysis_path,
            timeline_path,
            chunks_dir,
            language=language,
        )
        print("\n" + "=" * 64)
        print("  High-accuracy AI analysis is complete." if english else "  高精度AI解析が完了しました")
        print(f"  PDF: {pdf_path}")
        print(
            f"  Key scenes analyzed: {len(key_slides)}"
            if english
            else f"  解析した重要場面: {len(key_slides)}件"
        )
        print(
            "  Intermediate files were removed (only the recording, PC audio, and PDF remain)."
            if english
            else "  中間ファイルは削除しました（録画・PC音声・PDFのみ保存）"
        )
        print("=" * 64)
        return result
    except (Exception, KeyboardInterrupt) as exc:
        state["status"] = "interrupted"
        state["last_error"] = str(exc) or exc.__class__.__name__
        state["updated_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
        _write_json_atomic(state_path, state)
        _register_pending_job(state_path, state)
        print(
            "\nSaved analysis progress. You can resume from this point next time."
            if english
            else "\n解析の進行状況を保存しました。次回は途中から再開できます。"
        )
        print(f"Resume data: {state_path}" if english else f"再開データ: {state_path}")
        raise


def resume_analysis(
    state_path: str | os.PathLike[str],
    *,
    require_consent: bool = True,
    language: str = "ja",
    max_candidates: int | None = None,
    max_audio_minutes: int | None = None,
) -> dict[str, Any]:
    english = language == "en"
    path = Path(state_path).expanduser().resolve()
    if path.is_dir():
        path = path / STATE_FILENAME
    if not path.is_file():
        raise FileNotFoundError(f"Resume data not found: {path}" if english else f"再開データが見つかりません: {path}")
    try:
        state = _read_json(path)
        source = state["source"]["path"]
        options = state.get("options", {})
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise RuntimeError("Could not read resume data." if english else "再開データを読み取れませんでした。") from exc
    saved_language = options.get("language")
    if saved_language in {"ja", "en"}:
        language = saved_language
    if state.get("job_type") == "audio_transcribe":
        return transcribe_audio_only(
            source, output_dir=path.parent, require_consent=require_consent,
            language=language,
            max_audio_minutes=max_audio_minutes if max_audio_minutes is not None else int(options.get("max_audio_minutes", 120)),
            preserve_source=bool(options.get("preserve_source", False)),
        )
    return analyze_with_gemini(
        source,
        audio_path=state.get("audio_path"),
        output_dir=path.parent,
        require_consent=require_consent,
        max_candidates=max_candidates if max_candidates is not None else int(options.get("max_candidates", 30)),
        max_key_slides=int(options.get("max_key_slides", 20)),
        language=language,
        max_audio_minutes=max_audio_minutes if max_audio_minutes is not None else int(options.get("max_audio_minutes", 120)),
    )


def transcribe_audio_only(
    audio_path: str | os.PathLike[str],
    *,
    output_dir: str | os.PathLike[str] | None = None,
    language: str = "ja",
    max_audio_minutes: int = 120,
    require_consent: bool = True,
    preserve_source: bool = False,
) -> dict[str, Any]:
    """PC音声の文字起こしと議事録PDF生成（画像解析なし）。"""
    from timeline_analysis import transcribe_whole
    from workflow_control import checkpoint, notify
    from audio_transcriber import (
        TranscriptOutputLimitError,
        create_pdf,
        generate_title_from_text,
        transcribe_with_gemini,
    )

    language = "en" if language == "en" else "ja"
    english = language == "en"
    source_audio = Path(audio_path).expanduser().resolve()
    # Non-WAV inputs are imported media, never recordings owned by this app.
    preserve_source = preserve_source or source_audio.suffix.lower() != ".wav"
    if not source_audio.is_file():
        raise FileNotFoundError(
            f"Audio file not found: {source_audio}"
            if english
            else f"音声ファイルが見つかりません: {source_audio}"
        )

    if output_dir is None:
        folder_name = "Analysis Results" if english else "文字起こし結果"
        if preserve_source:
            folder_name = f"{source_audio.name}_{folder_name}"
        destination = source_audio.parent / folder_name
    else:
        destination = Path(output_dir).expanduser().resolve()
    destination.mkdir(parents=True, exist_ok=True)

    state_path = destination / STATE_FILENAME
    chunks_dir = destination / "Transcript_Chunks"
    transcript_path = destination / "Transcript_Progress.json"
    resumed = state_path.is_file()
    if resumed:
        state = _read_json(state_path)
        if state.get("job_type") != "audio_transcribe" or state["source"]["path"] != str(source_audio):
            raise ValueError("Resume data belongs to a different source / 別の入力の再開データです")
        _validate_source_identity(source_audio, state["source"], language)
        if state["options"].get("language") != language:
            raise ValueError("Resume using the saved language / 保存時の言語で再開してください")
        preserve_source = preserve_source or bool(state["options"].get("preserve_source", False))
    else:
        state = {"version": STATE_VERSION, "job_type": "audio_transcribe",
                 "source": _source_identity(source_audio), "completed_stages": [],
                 "options": {"language": language, "max_audio_minutes": max_audio_minutes,
                             "preserve_source": preserve_source},
                 "created_at": dt.datetime.now().astimezone().isoformat(timespec="seconds")}
    state["options"]["preserve_source"] = preserve_source
    try:
        _set_stage(state_path, state, "音声準備")
        prepared_audio = source_audio
        intermediate_audio = destination / ".input_audio.wav"
        if intermediate_audio.resolve() == source_audio:
            raise ValueError("The input must not be the temporary audio / 元音声と一時音声は別のファイルにしてください")
        try:
            with wave.open(os.fspath(source_audio), "rb") as audio_info:
                audio_duration = audio_info.getnframes() / audio_info.getframerate()
        except (wave.Error, EOFError):
            # PyAV handles MP3, M4A, FLAC and other audio codecs locally.
            prepared_audio = extract_audio_locally(source_audio, intermediate_audio, language)
            with wave.open(os.fspath(prepared_audio), "rb") as audio_info:
                audio_duration = audio_info.getnframes() / audio_info.getframerate()
        else:
            if preserve_source:
                # Upload compression writes temporary siblings. Keep all of them
                # in our result folder, away from the user's original media.
                shutil.copyfile(source_audio, intermediate_audio)
                prepared_audio = intermediate_audio
        if audio_duration <= 0 or max_audio_minutes < 1:
            raise ValueError("Audio is empty or the limit is invalid / 音声が空、または上限が不正です")
        if audio_duration > max_audio_minutes * 60:
            raise ValueError("Audio exceeds the configured limit / 音声時間が設定した上限を超えています")
        notify(kind="plan", images=0, audio_minutes=round(audio_duration / 60, 2))
        if require_consent and not _ask_cloud_consent(language, audio_only=True):
            raise RuntimeError("Upload declined. Audio is saved locally; you can resume later."
                               if english else "送信をキャンセルしました。音声はPCに保存済みです。後から再開できます。")
        checkpoint()
        api_key = _get_api_key(language)
        _set_stage(state_path, state, "文字起こし")
        if "文字起こし" in state["completed_stages"] and transcript_path.is_file():
            transcript = _read_json(transcript_path)["text"]
        else:
            transcript, timeline = transcribe_whole(
                prepared_audio, api_key, transcribe_with_gemini,
                language=language, max_audio_minutes=max_audio_minutes, timestamps=False,
            )
            transcript = (transcript or "").strip()
            if not transcript:
                raise RuntimeError("Gemini returned an empty transcript." if english else "Geminiの文字起こし結果が空でした。")
            _write_json_atomic(transcript_path, {"text": transcript, "segments": timeline})
            _set_stage(state_path, state, "文字起こし", completed=True, artifact=transcript_path)

        _set_stage(state_path, state, "PDF生成")
        title = state.get("title")
        if not title:
            title = _safe_filename(
                generate_title_from_text(transcript, api_key=api_key, language=language),
                fallback="Audio Transcription" if english else "音声文字起こし",
            )
            state["title"] = title
            _set_stage(state_path, state, "PDF生成")
        pdf_path = destination / (
            f"{title}_Transcription_Report.pdf" if english else f"{title}_文字起こしレポート.pdf"
        )
        display_audio_name = "PC Audio.wav" if english and not preserve_source else source_audio.name
        _publish_pdf(
            create_pdf, pdf_path, full_text=transcript, timestamped_text="",
            audio_filename=display_audio_name,
            key_slides=None, document_title=title, language=language,
        )
        # The verified PDF must exist before compressing or removing source audio.
        from audio_compression import prepare_storage_audio
        saved_storage_audio = source_audio
        if not preserve_source:
            try:
                saved_storage_audio = prepare_storage_audio(source_audio, delete_source_on_success=True)
            except OSError as exc:
                print(f"Audio compression skipped / 音声圧縮を省略: {exc}")
        result = {"success": True, "resumed": resumed, "output_dir": str(destination),
                  "pdf": str(pdf_path), "audio": str(saved_storage_audio),
                  "transcript_chars": len(transcript), "mode": "audio_transcribe"}
        _remove_pending_job(destination)
        partials = [Path(path) for path in state.get("partial_transcripts", [])
                    if isinstance(path, str) and Path(path).name.startswith(
                        ("Incomplete_Transcript_", "未完了の文字起こし_"))]
        _cleanup_completed_analysis(destination, pdf_path, transcript_path, chunks_dir,
                                    intermediate_audio, *partials, language=language)
        print(f"\nAudio transcription complete.\nPDF: {pdf_path}" if english
              else f"\n音声の文字起こしが完了しました。\nPDF: {pdf_path}")
        return result
    except (Exception, KeyboardInterrupt) as exc:
        if isinstance(exc, TranscriptOutputLimitError) and exc.partial_text:
            try:
                prefix = "Incomplete_Transcript_" if english else "未完了の文字起こし_"
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination,
                                                 prefix=prefix, suffix=".txt", delete=False) as partial:
                    partial.write(("INCOMPLETE: generation reached the output limit.\n\n" if english else
                                   "【未完了】出力上限で途切れた途中の文字起こしです。全文ではありません。\n\n")
                                  + exc.partial_text)
                    partial_path = partial.name
                state.setdefault("partial_transcripts", []).append(partial_path)
                print(("Incomplete transcript saved: " if english else "途中の文字起こしを保存しました: ")
                      + partial_path)
            except OSError:
                pass  # Preserve the original provider error and recording.
        state["status"] = "interrupted"
        state["last_error"] = str(exc) or exc.__class__.__name__
        _write_json_atomic(state_path, state)
        _register_pending_job(state_path, state)
        raise



def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="音声と候補画像だけをGeminiへ送り、解析結果PDFを生成します。"
    )
    parser.add_argument("video", nargs="?", help="解析する動画")
    parser.add_argument("--audio", help="別録音したPC音声")
    parser.add_argument("--output-dir", help="出力先")
    parser.add_argument("--resume", help="未完了解析のフォルダまたは再開データ")
    parser.add_argument("--yes", action="store_true", help="クラウド送信確認を省略")
    parser.add_argument("--max-candidates", type=int, default=30)
    parser.add_argument("--max-key-slides", type=int, default=20)
    parser.add_argument("--language", choices=("ja", "en"), default="ja")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    english = args.language == "en"
    if args.max_candidates < 1 or args.max_key_slides < 1:
        print(
            "Error: image counts must be at least 1."
            if english
            else "エラー: 画像枚数は1以上で指定してください。",
            file=sys.stderr,
        )
        return 2
    if not args.resume and not args.video:
        print(
            "Error: provide a video or --resume."
            if english
            else "エラー: 動画または --resume を指定してください。",
            file=sys.stderr,
        )
        return 2
    try:
        if args.resume:
            resume_analysis(
                args.resume,
                require_consent=not args.yes,
                language=args.language,
            )
        else:
            analyze_with_gemini(
                args.video,
                audio_path=args.audio,
                output_dir=args.output_dir,
                require_consent=not args.yes,
                max_candidates=args.max_candidates,
                max_key_slides=args.max_key_slides,
                language=args.language,
            )
    except (FileNotFoundError, RuntimeError, OSError, ValueError, KeyboardInterrupt) as exc:
        print(f"\nError: {exc}" if english else f"\nエラー: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
