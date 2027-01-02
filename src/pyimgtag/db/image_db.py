"""Image-progress domain: queries against the ``processed_images`` table.

Covers incremental-run bookkeeping (size/mtime freshness), tag management,
review-UI pagination, cleanup candidates, and drift-cleanup helpers. Schema
and migrations live in :class:`pyimgtag.db.progress_db.ProgressDB`.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pyimgtag.models import ImageResult

#: SQL name of :func:`pyimgtag.place_names.place_matches`, registered on every
#: connection by ProgressDB for the --city/--country filters.
PLACE_MATCH_SQL = "pyimgtag_place_match"

#: SQL name of the tag-matching lower(). SQLite's own LOWER folds ASCII only, so
#: "Óbidos" would not find the tag "óbidos".
TEXT_LOWER_SQL = "pyimgtag_lower"


def text_lower(value: object) -> str | None:
    """``str.lower`` for SQL; NULL stays NULL."""
    return None if value is None else str(value).lower()


if TYPE_CHECKING:
    from collections.abc import Iterator

logger = logging.getLogger(__name__)

# Default batch size for iter_image_paths; 1 000 rows per round-trip
# keeps memory usage low on a 22 k-photo library.
_DEFAULT_PATH_BATCH_SIZE: int = 1000


class ImageDB:
    """Image-progress queries over a shared SQLite connection.

    The connection (including schema and migrations) is owned by
    :class:`pyimgtag.db.progress_db.ProgressDB`; this class only issues
    domain queries against it.
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        """Bind the domain helper to the facade's open connection."""
        self._conn = conn

    def is_processed(self, file_path: Path) -> bool:
        """Return True if the file was already successfully processed and hasn't changed.

        Rows with status != 'ok' (e.g. transient Ollama failures) are treated as
        not processed so they will be retried on the next run.
        """
        row = self._conn.execute(
            "SELECT file_size, file_mtime, status FROM processed_images WHERE file_path = ?",
            (str(file_path),),
        ).fetchone()
        if row is None:
            return False
        if row[2] != "ok":
            return False
        try:
            stat = file_path.stat()
        except OSError:
            return False
        return row[0] == stat.st_size and row[1] == stat.st_mtime

    def mark_done(self, file_path: Path, result: ImageResult) -> None:
        """Record a processed image result.

        The hash and dimensions of an earlier ``dedup scan`` are kept only while
        the file has the recorded size and mtime: a changed file may be another
        picture, and a stale hash would offer it as a duplicate.
        A *result* that carries the same hash says that the picture is the same.

        If ``file_path.stat()`` fails (permission error, vanished file), the
        stored size/mtime fall back to ``0``/``0.0``. Such a row can never match
        a real file in :meth:`is_processed`, so the file would be re-processed on
        every subsequent run; the failure is logged at debug level.
        """
        try:
            stat = file_path.stat()
            size = stat.st_size
            mtime = stat.st_mtime
        except OSError as e:
            logger.debug("stat() failed for %s; recording size/mtime as 0: %s", file_path, e)
            size = 0
            mtime = 0.0
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO processed_images
                    (file_path, file_size, file_mtime, tags, scene_summary,
                     processed_at, status, error_message,
                     scene_category, emotional_tone, cleanup_class, has_text,
                     text_summary, event_hint, significance,
                     nearest_city, nearest_region, nearest_country, image_date,
                     phash, gps_lat, gps_lon, media_type, duration_sec,
                     nearest_country_code)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(file_path) DO UPDATE SET
                    file_size = excluded.file_size,
                    file_mtime = excluded.file_mtime,
                    tags = excluded.tags,
                    scene_summary = excluded.scene_summary,
                    processed_at = excluded.processed_at,
                    status = excluded.status,
                    error_message = excluded.error_message,
                    scene_category = excluded.scene_category,
                    emotional_tone = excluded.emotional_tone,
                    cleanup_class = excluded.cleanup_class,
                    has_text = excluded.has_text,
                    text_summary = excluded.text_summary,
                    event_hint = excluded.event_hint,
                    significance = excluded.significance,
                    nearest_city = excluded.nearest_city,
                    nearest_region = excluded.nearest_region,
                    nearest_country = excluded.nearest_country,
                    image_date = excluded.image_date,
                    phash = COALESCE(excluded.phash, CASE
                        WHEN processed_images.file_size IS excluded.file_size
                         AND processed_images.file_mtime IS excluded.file_mtime
                        THEN processed_images.phash END),
                    width = CASE
                        WHEN processed_images.phash = excluded.phash
                          OR (processed_images.file_size IS excluded.file_size
                         AND processed_images.file_mtime IS excluded.file_mtime)
                        THEN processed_images.width END,
                    height = CASE
                        WHEN processed_images.phash = excluded.phash
                          OR (processed_images.file_size IS excluded.file_size
                         AND processed_images.file_mtime IS excluded.file_mtime)
                        THEN processed_images.height END,
                    gps_lat = excluded.gps_lat,
                    gps_lon = excluded.gps_lon,
                    media_type = excluded.media_type,
                    duration_sec = excluded.duration_sec,
                    nearest_country_code = excluded.nearest_country_code
                """,
                (
                    str(file_path),
                    size,
                    mtime,
                    json.dumps(result.tags),
                    result.scene_summary,
                    datetime.now(timezone.utc).isoformat(),
                    result.processing_status,
                    result.error_message,
                    result.scene_category,
                    result.emotional_tone,
                    result.cleanup_class,
                    1 if result.has_text else 0,
                    result.text_summary,
                    result.event_hint,
                    result.significance,
                    result.nearest_city,
                    result.nearest_region,
                    result.nearest_country,
                    result.image_date,
                    # ``run --dedup`` computes this; persisting it here means
                    # ``dedup scan`` has nothing left to hash for those photos.
                    result.phash,
                    # EXIF coordinates back the /map page; ``None`` for photos
                    # without GPS, which the map reports as "not on map".
                    result.gps_lat,
                    result.gps_lon,
                    # 'image' unless the pipeline aggregated keyframes for a clip.
                    getattr(result, "media_type", "image") or "image",
                    getattr(result, "duration_sec", None),
                    getattr(result, "nearest_country_code", None),
                ),
            )

    def get_stats(self) -> dict:
        """Return counts of processed images by status."""
        total = self._conn.execute("SELECT COUNT(*) FROM processed_images").fetchone()[0]
        ok = self._conn.execute(
            "SELECT COUNT(*) FROM processed_images WHERE status = 'ok'"
        ).fetchone()[0]
        error = self._conn.execute(
            "SELECT COUNT(*) FROM processed_images WHERE status = 'error'"
        ).fetchone()[0]
        return {"total": total, "ok": ok, "error": error}

    def reset_all(self) -> int:
        """Delete all rows from the processed_images table. Returns count deleted."""
        cur = self._conn.execute("SELECT COUNT(*) FROM processed_images")
        count = cur.fetchone()[0]
        with self._conn:
            self._conn.execute("DELETE FROM processed_images")
        return count

    def reset_by_status(self, status: str) -> int:
        """Delete rows with the given status (e.g. 'error'). Returns count deleted."""
        cur = self._conn.execute(
            "SELECT COUNT(*) FROM processed_images WHERE status = ?", (status,)
        )
        count = cur.fetchone()[0]
        with self._conn:
            self._conn.execute("DELETE FROM processed_images WHERE status = ?", (status,))
        return count

    _QUERY_SORTS: dict[str, str] = {
        "path_asc": "pi.file_path ASC",
        "path_desc": "pi.file_path DESC",
        "newest": "pi.processed_at DESC, pi.file_path ASC",
        "oldest": "pi.processed_at ASC, pi.file_path ASC",
        "judge_desc": "js.weighted_score DESC NULLS LAST, pi.file_path ASC",
        "judge_asc": "js.weighted_score ASC NULLS LAST, pi.file_path ASC",
        "shot_desc": "pi.image_date DESC NULLS LAST, pi.file_path ASC",
        "shot_asc": "pi.image_date ASC NULLS LAST, pi.file_path ASC",
    }

    #: The column a sort orders by before the path; the path sorts have none.
    _SORT_KEY_COLUMNS: dict[str, str] = {
        "newest": "pi.processed_at",
        "oldest": "pi.processed_at",
        "judge_desc": "js.weighted_score",
        "judge_asc": "js.weighted_score",
        "shot_desc": "pi.image_date",
        "shot_asc": "pi.image_date",
    }

    @classmethod
    def _after_cursor(
        cls, sort: str, path: str, key: str | float | None
    ) -> tuple[str, list[object]]:
        """The ``(sql, params)`` selecting the rows that sort after ``(key, path)``."""
        column = cls._SORT_KEY_COLUMNS.get(sort)
        if column is None:
            compare = "<" if sort == "path_desc" else ">"
            return f"pi.file_path {compare} ?", [path]
        # Rows without a value come first in "oldest" and last in every other order.
        nulls_first = sort == "oldest"
        if key is None:
            sql = f"{column} IS NULL AND pi.file_path > ?"
            if nulls_first:
                sql = f"({sql}) OR {column} IS NOT NULL"
            return f"({sql})", [path]
        compare = "<" if sort in ("newest", "judge_desc", "shot_desc") else ">"
        sql = f"{column} {compare} ? OR ({column} = ? AND pi.file_path > ?)"
        if not nulls_first:
            sql += f" OR {column} IS NULL"
        return f"({sql})", [key, key, path]

    @staticmethod
    def _bbox_conditions(bbox: tuple[float, float, float, float]) -> tuple[str, list[object]]:
        """Return the ``(sql, params)`` pair selecting rows inside *bbox*.

        ``bbox`` is ``(lat1, lon1, lat2, lon2)`` and the box is inclusive on
        every edge. Latitudes are normalised to ``min``/``max`` order. When
        ``lon1 > lon2`` the box is read as crossing the antimeridian and the
        longitude test becomes ``lon >= lon1 OR lon <= lon2`` so, for example,
        ``170 → -170`` selects the 20-degree strip around 180 rather than the
        340-degree complement.
        """
        lat1, lon1, lat2, lon2 = bbox
        lat_lo, lat_hi = (lat1, lat2) if lat1 <= lat2 else (lat2, lat1)
        if lon1 <= lon2:
            lon_sql = "pi.gps_lon BETWEEN ? AND ?"
            lon_params: list[object] = [lon1, lon2]
        else:
            lon_sql = "(pi.gps_lon >= ? OR pi.gps_lon <= ?)"
            lon_params = [lon1, lon2]
        sql = (
            "(pi.gps_lat IS NOT NULL AND pi.gps_lon IS NOT NULL "
            "AND pi.gps_lat BETWEEN ? AND ? AND " + lon_sql + ")"
        )
        return sql, [lat_lo, lat_hi, *lon_params]

    @staticmethod
    def _build_query_conditions(
        tag: str | None = None,
        has_text: bool | None = None,
        cleanup_class: str | None = None,
        scene_category: str | None = None,
        city: str | None = None,
        country: str | None = None,
        status: str | None = None,
        min_judge_score: int | None = None,
        max_judge_score: int | None = None,
        judged: bool | None = None,
        tags_any: list[str] | None = None,
        bbox: tuple[float, float, float, float] | None = None,
        date_prefix: str | None = None,
        media_type: str | None = None,
        event_id: int | None = None,
    ) -> tuple[list[str], list[object]]:
        """Translate filter arguments into ``(conditions, params)`` for query_images."""
        conditions: list[str] = []
        params: list[object] = []

        if bbox is not None:
            bbox_sql, bbox_params = ImageDB._bbox_conditions(bbox)
            conditions.append(bbox_sql)
            params.extend(bbox_params)
        if date_prefix:
            # image_date is ISO-8601 ("YYYY-MM-DD...") or raw EXIF ("YYYY:MM:DD...").
            # Match both spellings via half-open range predicates so idx_pi_image_date
            # can still serve the query and colon-dated legacy rows are never missed.
            if "-" in date_prefix:
                colon_prefix = date_prefix.replace("-", ":")
                conditions.append(
                    "((pi.image_date >= ? AND pi.image_date < ?) "
                    "OR (pi.image_date >= ? AND pi.image_date < ?))"
                )
                params.extend(
                    [date_prefix, date_prefix + "\uffff", colon_prefix, colon_prefix + "\uffff"]
                )
            else:
                conditions.append("(pi.image_date >= ? AND pi.image_date < ?)")
                params.extend([date_prefix, date_prefix + "\uffff"])
        if event_id is not None:
            # Served by idx_event_members_event; filtering here (not after the
            # query) keeps LIMIT meaning "N photos of this event".
            conditions.append(
                "pi.file_path IN (SELECT file_path FROM event_members WHERE event_id = ?)"
            )
            params.append(int(event_id))
        if media_type:
            # COALESCE so a row written before the column existed, and never
            # touched since, still reads as the image it is.
            conditions.append("COALESCE(pi.media_type, 'image') = ?")
            params.append(media_type)

        if tag is not None:
            escaped = tag.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            conditions.append(
                "pi.tags IS NOT NULL AND json_valid(pi.tags) AND "
                "EXISTS (SELECT 1 FROM json_each(pi.tags) "
                f"WHERE {TEXT_LOWER_SQL}(value) LIKE {TEXT_LOWER_SQL}(?) ESCAPE '\\')"  # nosec B608
            )
            params.append(f"%{escaped}%")
        if tags_any is not None:
            wanted = [t.lower() for t in tags_any]
            if not wanted:
                conditions.append("0")  # an empty set matches nothing
            else:
                # Placeholders are generated "?" markers; the values are bound.
                placeholders = ", ".join("?" for _ in wanted)
                clause = (
                    "pi.tags IS NOT NULL AND json_valid(pi.tags) AND "  # nosec B608
                    "EXISTS (SELECT 1 FROM json_each(pi.tags) WHERE "
                    + TEXT_LOWER_SQL
                    + "(value) IN ("
                    + placeholders  # nosec B608
                    + "))"
                )
                conditions.append(clause)
                params.extend(wanted)
        if has_text is True:
            conditions.append("pi.has_text = 1")
        elif has_text is False:
            conditions.append("(pi.has_text = 0 OR pi.has_text IS NULL)")
        if cleanup_class is not None:
            conditions.append("pi.cleanup_class = ?")
            params.append(cleanup_class)
        if scene_category is not None:
            conditions.append("pi.scene_category = ?")
            params.append(scene_category)
        # Accent- and case-insensitive, and an English name or a country code
        # also finds the stored native one (see place_terms). A country code
        # is compared with the stored ISO code where the row has one.
        if city is not None:
            conditions.append(f"{PLACE_MATCH_SQL}(pi.nearest_city, ?, ?)")
            params.extend([city, "city"])
        if country is not None:
            conditions.append(
                f"{PLACE_MATCH_SQL}(pi.nearest_country, ?, ?, pi.nearest_country_code)"
            )
            params.extend([country, "country"])
        if status is not None:
            conditions.append("pi.status = ?")
            params.append(status)
        if min_judge_score is not None:
            conditions.append("js.weighted_score >= ?")
            params.append(min_judge_score)
        if max_judge_score is not None:
            conditions.append("js.weighted_score <= ?")
            params.append(max_judge_score)
        if judged is True:
            conditions.append("js.weighted_score IS NOT NULL")
        elif judged is False:
            conditions.append("js.weighted_score IS NULL")

        return conditions, params

    @staticmethod
    def _build_images_query(
        conditions: list[str],
        order_clause: str,
        limit: int | None,
        offset: int = 0,
        key_column: str | None = None,
    ) -> str:
        """Assemble the SELECT SQL for query_images from pre-validated parts."""
        where = ("WHERE " + " AND ".join(conditions)) if conditions else ""
        if limit is not None:
            safe_limit = max(0, min(int(limit), (1 << 63) - 1))
            limit_clause = f"LIMIT {safe_limit}"
        elif offset > 0:
            limit_clause = "LIMIT -1"
        else:
            limit_clause = ""
        if offset > 0:
            limit_clause += " OFFSET ?"
        return (  # nosec B608
            "SELECT pi.file_path, pi.tags, pi.scene_summary, pi.processed_at, pi.status, "
            "pi.cleanup_class, pi.scene_category, pi.emotional_tone, pi.event_hint, "
            "pi.significance, pi.nearest_city, pi.nearest_region, pi.nearest_country, "
            "pi.error_message, js.weighted_score, js.reason, js.verdict, pi.image_date, "
            "pi.gps_lat, pi.gps_lon, COALESCE(pi.media_type, 'image'), pi.duration_sec"
            + (f", {key_column} " if key_column else " ")  # nosec B608
            + "FROM processed_images pi "
            "LEFT JOIN judge_scores js ON js.file_path = pi.file_path "
            + where  # nosec B608
            + f" ORDER BY {order_clause} "  # nosec B608
            + limit_clause
        )

    def query_images(
        self,
        tag: str | None = None,
        has_text: bool | None = None,
        cleanup_class: str | None = None,
        scene_category: str | None = None,
        city: str | None = None,
        country: str | None = None,
        status: str | None = None,
        limit: int | None = None,
        min_judge_score: int | None = None,
        max_judge_score: int | None = None,
        judged: bool | None = None,
        sort: str = "path_asc",
        tags_any: list[str] | None = None,
        bbox: tuple[float, float, float, float] | None = None,
        date_prefix: str | None = None,
        media_type: str | None = None,
        event_id: int | None = None,
        offset: int = 0,
        with_sort_key: bool = False,
    ) -> list[dict]:
        """Query images with advanced filters.

        Args:
            tag: Case-insensitive substring match against any tag value.
            tags_any: Case-insensitive *exact* match against any of these tag
                values (used for vocabulary hierarchy roll-up). Combinable with
                ``tag``; an empty list matches nothing.
            has_text: True = only images with text; False = only without; None = any.
            cleanup_class: Exact match against cleanup_class ('delete', 'review', etc.).
            scene_category: Exact match against scene_category.
            city: Case-insensitive substring match against nearest_city.
            country: Case-insensitive substring match against nearest_country.
            status: Exact match against status ('ok', 'error').
            limit: Max rows to return. None = no limit.
            min_judge_score: Only return images whose judge weighted_score >= this value.
            max_judge_score: Only return images whose judge weighted_score <= this value.
            judged: True = only images with a judge_scores row; False = only un-judged;
                None = any.
            sort: One of ``path_asc`` (default), ``path_desc``, ``newest``,
                ``oldest``, ``judge_desc``, ``judge_asc``, ``shot_desc``,
                ``shot_asc``.
            bbox: ``(lat1, lon1, lat2, lon2)`` inclusive geographic box; only
                photos with stored EXIF coordinates inside it are returned.
                ``lon1 > lon2`` means the box crosses the antimeridian.
            date_prefix: ISO-8601 prefix matched against ``image_date`` —
                ``"2024"`` (year), ``"2024-03"`` (month), ``"2024-03-17"`` (day).
            media_type: ``"image"`` or ``"video"``. Rows written before video
                support carry ``'image'`` from the migration default, so this
                never hides an older library.
            event_id: Only members of this event (see ``events list``).
            offset: Row offset for pagination (default 0).
            with_sort_key: Add ``sort_key`` to every row: the value the sort
                orders by before the path, None for the path sorts. See
                :meth:`query_position`.

        Returns:
            List of image metadata dicts.
        """
        conditions, params = self._build_query_conditions(
            tag,
            has_text,
            cleanup_class,
            scene_category,
            city,
            country,
            status,
            min_judge_score,
            max_judge_score,
            judged,
            tags_any,
            bbox,
            date_prefix,
            media_type,
            event_id,
        )
        order_clause = self._QUERY_SORTS.get(sort, self._QUERY_SORTS["path_asc"])
        safe_offset = max(0, min(int(offset), (1 << 63) - 1))
        key_column = self._SORT_KEY_COLUMNS.get(sort) if with_sort_key else None
        query = self._build_images_query(conditions, order_clause, limit, safe_offset, key_column)
        if safe_offset > 0:
            params.append(safe_offset)
        rows = self._conn.execute(query, params).fetchall()
        found = [self._query_row_to_dict(r) for r in rows]
        if with_sort_key:
            for item, row in zip(found, rows):
                item["sort_key"] = row[-1] if key_column else None
        return found

    def query_position(
        self, after_path: str, after_key: str | float | None, sort: str, **filters: Any
    ) -> tuple[int, int]:
        """Where a cursor stands in the results of a query.

        The cursor is the path and ``sort_key`` of a row that was read earlier.
        The row itself may have left the results or the library since.

        Args:
            after_path: ``file_path`` of that row.
            after_key: ``sort_key`` of that row.
            sort: The sort of the query, as for :meth:`query_images`.
            **filters: The filters of the query, as for :meth:`query_images`.

        Returns:
            The number of matches that sort at or before the cursor, which is
            the offset of the first one after it, and the number of all matches.
        """
        conditions, params = self._build_query_conditions(**filters)
        after, after_params = self._after_cursor(sort, after_path, after_key)
        where = ("WHERE " + " AND ".join(conditions)) if conditions else ""
        # The parameters of the cursor come first: it is in the SELECT list.
        total, following = self._conn.execute(
            f"SELECT COUNT(*), COALESCE(SUM({after}), 0) FROM processed_images pi "  # nosec B608
            f"LEFT JOIN judge_scores js ON js.file_path = pi.file_path {where}",
            after_params + params,
        ).fetchone()
        return total - following, total

    @staticmethod
    def _query_row_to_dict(row: tuple) -> dict:
        """Convert a query_images SELECT row to a metadata dict.

        Columns 14-16 (``js.weighted_score``, ``js.reason``, ``js.verdict``)
        come from the LEFT JOIN with ``judge_scores`` and are ``None`` for any
        image that has not been judged yet; the trailing columns 17-19 are
        ``pi.image_date``, ``pi.gps_lat`` and ``pi.gps_lon``.
        """
        file_path: str = row[0]
        tags_raw: str | None = row[1]
        try:
            tags_list: list[str] = json.loads(tags_raw) if tags_raw else []
        except (json.JSONDecodeError, TypeError):
            tags_list = []
        weighted_raw = row[14] if len(row) > 14 else None
        return {
            "file_path": file_path,
            "file_name": Path(file_path).name,
            "tags_list": tags_list,
            "scene_summary": row[2],
            "processed_at": row[3],
            "status": row[4],
            "cleanup_class": row[5],
            "scene_category": row[6],
            "emotional_tone": row[7],
            "event_hint": row[8],
            "significance": row[9],
            "nearest_city": row[10],
            "nearest_region": row[11],
            "nearest_country": row[12],
            "error_message": row[13] if len(row) > 13 else None,
            "judge_score": int(round(float(weighted_raw))) if weighted_raw is not None else None,
            "judge_reason": row[15] if len(row) > 15 else None,
            "judge_verdict": row[16] if len(row) > 16 else None,
            "image_date": row[17] if len(row) > 17 else None,
            "gps_lat": row[18] if len(row) > 18 else None,
            "gps_lon": row[19] if len(row) > 19 else None,
            "media_type": (row[20] if len(row) > 20 else None) or "image",
            "duration_sec": row[21] if len(row) > 21 else None,
        }

    #: Every ``processed_images`` column worth exporting, in a fixed order so a
    #: CSV diff between two exports is readable. file_size/file_mtime are the
    #: incremental-run bookkeeping and are deliberately left out -- they say
    #: nothing about the photo.
    EXPORT_COLUMNS: tuple[str, ...] = (
        "file_path",
        "file_name",
        "media_type",
        "duration_sec",
        "status",
        "error_message",
        "processed_at",
        "image_date",
        "tags",
        "scene_summary",
        "scene_category",
        "emotional_tone",
        "cleanup_class",
        "significance",
        "event_hint",
        "has_text",
        "text_summary",
        "nearest_city",
        "nearest_region",
        "nearest_country",
        "gps_lat",
        "gps_lon",
        "width",
        "height",
        "phash",
        "judge_score",
        "judge_verdict",
        "judge_reason",
        "event_id",
        "event_name",
    )

    def export_rows(self) -> list[dict]:
        """Every row with everything the library knows about it.

        Deliberately not :meth:`query_images`: that one is shaped for the query
        UI and drops ``has_text``, ``text_summary``, ``phash`` and the pixel
        dimensions, which an export of "everything queryable" should carry. The
        judge score and the event a photo belongs to come from their own
        tables, so they are joined here rather than reconstructed by the caller.
        """
        sql = """
            SELECT pi.file_path, pi.media_type, pi.duration_sec, pi.status, pi.error_message,
                   pi.processed_at, pi.image_date, pi.tags, pi.scene_summary, pi.scene_category,
                   pi.emotional_tone, pi.cleanup_class, pi.significance, pi.event_hint,
                   pi.has_text, pi.text_summary, pi.nearest_city, pi.nearest_region,
                   pi.nearest_country, pi.gps_lat, pi.gps_lon, pi.width, pi.height, pi.phash,
                   js.weighted_score, js.verdict, js.reason, em.event_id, ev.name
              FROM processed_images pi
              LEFT JOIN judge_scores js ON js.file_path = pi.file_path
              LEFT JOIN event_members em ON em.file_path = pi.file_path
              LEFT JOIN events ev ON ev.id = em.event_id
             ORDER BY pi.file_path
        """
        rows = []
        for r in self._conn.execute(sql):
            try:
                tags = json.loads(r[7]) if r[7] else []
            except (TypeError, json.JSONDecodeError):
                tags = []
            score = r[24]
            rows.append(
                {
                    "file_path": r[0],
                    "file_name": Path(r[0]).name,
                    "media_type": r[1] or "image",
                    "duration_sec": r[2],
                    "status": r[3],
                    "error_message": r[4],
                    "processed_at": r[5],
                    "image_date": r[6],
                    "tags": tags,
                    "scene_summary": r[8],
                    "scene_category": r[9],
                    "emotional_tone": r[10],
                    "cleanup_class": r[11],
                    "significance": r[12],
                    "event_hint": r[13],
                    "has_text": bool(r[14]),
                    "text_summary": r[15],
                    "nearest_city": r[16],
                    "nearest_region": r[17],
                    "nearest_country": r[18],
                    "gps_lat": r[19],
                    "gps_lon": r[20],
                    "width": r[21],
                    "height": r[22],
                    "phash": r[23],
                    "judge_score": int(round(float(score))) if score is not None else None,
                    "judge_verdict": r[25],
                    "judge_reason": r[26],
                    "event_id": r[27],
                    "event_name": r[28],
                }
            )
        return rows

    def get_tag_counts(self) -> list[tuple[str, int]]:
        """Return (tag, count) pairs sorted by count descending.

        Counts how many images have each distinct tag. Spellings that differ only
        in case are one tag, accented letters too, as for ``query --tag``.

        Returns:
            List of (tag_name, image_count) tuples.
        """
        rows = self._conn.execute(
            f"SELECT {TEXT_LOWER_SQL}(value) AS tag, COUNT(DISTINCT file_path) AS cnt "  # nosec B608
            "FROM processed_images, json_each(tags) "
            "WHERE tags IS NOT NULL AND json_valid(tags) "
            "GROUP BY tag ORDER BY cnt DESC, tag"
        ).fetchall()
        return [(r[0], r[1]) for r in rows]

    def place_names(self, kind: str) -> list[tuple[str, int]]:
        """Distinct stored place names of one kind, most photos first.

        Args:
            kind: ``"country"`` or ``"city"``.

        Returns:
            List of (name, image_count) tuples.
        """
        column = {"country": "nearest_country", "city": "nearest_city"}[kind]
        rows = self._conn.execute(
            f"SELECT {column}, COUNT(*) AS cnt FROM processed_images "  # nosec B608
            f"WHERE {column} IS NOT NULL AND {column} != '' "
            f"GROUP BY {column} ORDER BY cnt DESC, {column}"
        ).fetchall()
        return [(r[0], r[1]) for r in rows]

    def _iter_tag_rows(self) -> list[tuple[str, list[str]]]:
        """Return ``(file_path, tags)`` for every row that has tags.

        Used by :meth:`rename_tag`, :meth:`delete_tag`, and
        :meth:`merge_tags` to share the fetch-parse boilerplate.  Rows
        whose ``tags`` column cannot be parsed as JSON are silently
        excluded.
        """
        rows = self._conn.execute(
            "SELECT file_path, tags FROM processed_images WHERE tags IS NOT NULL"
        ).fetchall()
        result = []
        for file_path, tags_raw in rows:
            try:
                tags: list[str] = json.loads(tags_raw)
            except (json.JSONDecodeError, TypeError):
                continue
            result.append((file_path, tags))
        return result

    def _write_tags(self, file_path: str, new_tags: list[str]) -> None:
        """Overwrite the tags for *file_path* inside an open transaction."""
        self._conn.execute(
            "UPDATE processed_images SET tags = ? WHERE file_path = ?",
            (json.dumps(new_tags), file_path),
        )

    def rename_tag(self, old_tag: str, new_tag: str) -> int:
        """Rename a tag across all images.

        Replaces every occurrence of *old_tag* (case-insensitive) with *new_tag*
        (lowercased). An image that already has *new_tag* keeps that one and only
        loses *old_tag*. All other tags stay as they are. When the two differ only in
        capitals, the tag stays, in small letters.

        Args:
            old_tag: The tag to rename.
            new_tag: The replacement tag (will be lowercased).

        Returns:
            Number of images updated.
        """
        old_lower = old_tag.lower()
        new_lower = new_tag.lower()
        updated = 0
        with self._conn:
            for file_path, tags in self._iter_tag_rows():
                tags_lower = [t.lower() for t in tags]
                if old_lower not in tags_lower:
                    continue
                new_tags = [t for t in tags if t.lower() != old_lower]
                if new_lower == old_lower or new_lower not in tags_lower:
                    new_tags.insert(tags_lower.index(old_lower), new_lower)
                self._write_tags(file_path, new_tags)
                updated += 1
        return updated

    def delete_tag(self, tag: str) -> int:
        """Remove a tag from all images that have it.

        Args:
            tag: The tag to delete (case-insensitive match).

        Returns:
            Number of images updated.
        """
        tag_lower = tag.lower()
        updated = 0
        with self._conn:
            for file_path, tags in self._iter_tag_rows():
                new_tags = [t for t in tags if t.lower() != tag_lower]
                if len(new_tags) == len(tags):
                    continue
                self._write_tags(file_path, new_tags)
                updated += 1
        return updated

    def merge_tags(self, source_tag: str, target_tag: str) -> int:
        """Merge *source_tag* into *target_tag*.

        For every image that has *source_tag*, removes it and adds *target_tag*
        (if not already present). The *target_tag* is lowercased.

        Args:
            source_tag: The tag to replace (case-insensitive match).
            target_tag: The tag to add (will be lowercased).

        Returns:
            Number of images updated.
        """
        src_lower = source_tag.lower()
        tgt_lower = target_tag.lower()
        updated = 0
        with self._conn:
            for file_path, tags in self._iter_tag_rows():
                tags_lower = [t.lower() for t in tags]
                if src_lower not in tags_lower:
                    continue
                new_tags = [t for t in tags if t.lower() != src_lower]
                if tgt_lower not in [t.lower() for t in new_tags]:
                    new_tags.append(tgt_lower)
                self._write_tags(file_path, new_tags)
                updated += 1
        return updated

    def get_cleanup_candidates(self, include_review: bool = False) -> list[dict]:
        """Return photos flagged for cleanup.

        Returns list of dicts with keys: file_path, file_name (basename),
        cleanup_class, tags, scene_summary, image_date, nearest_city, nearest_country.
        Always includes cleanup_class='delete'. If include_review=True, also includes 'review'.
        Orders by file_path.
        """
        if include_review:
            placeholders = "?, ?"
            params: tuple = ("delete", "review")
        else:
            placeholders = "?"
            params = ("delete",)
        # Parameterized query; placeholders are code-controlled literals
        query = (  # nosec B608
            "SELECT file_path, tags, scene_summary, image_date, cleanup_class, "
            "nearest_city, nearest_country "
            "FROM processed_images "
            "WHERE cleanup_class IN ("
            + placeholders  # nosec B608
            + ") "
            "ORDER BY file_path"
        )
        rows = self._conn.execute(query, params).fetchall()

        result = []
        for row in rows:
            file_path = row[0]
            result.append(
                {
                    "file_path": file_path,
                    "file_name": Path(file_path).name,
                    "tags": row[1],
                    "scene_summary": row[2],
                    "image_date": row[3],
                    "cleanup_class": row[4],
                    "nearest_city": row[5],
                    "nearest_country": row[6],
                }
            )
        return result

    # --- review UI query/update methods ---

    # SQLite basename idiom over the separator-normalized path NORM
    # (backslashes folded to '/' so Windows paths work too):
    # replace(NORM, '/', '') yields the set of non-slash characters,
    # rtrim(NORM, <that>) strips the basename off the right (stopping at the
    # last '/'), and the outer replace() removes that directory prefix.
    # A file_path tie-breaker keeps pagination stable for duplicate basenames.
    _NORM_PATH = "replace(file_path, '\\', '/')"
    _NAME_SORT_EXPR = (
        f"LOWER(replace({_NORM_PATH}, rtrim({_NORM_PATH}, replace({_NORM_PATH}, '/', '')), ''))"
    )

    _GET_IMAGES_SORTS: dict[str, str] = {
        "path_asc": "file_path ASC",
        "path_desc": "file_path DESC",
        "newest": "processed_at DESC, file_path ASC",
        "oldest": "processed_at ASC, file_path ASC",
        "name_asc": f"{_NAME_SORT_EXPR} ASC, file_path ASC",
        "name_desc": f"{_NAME_SORT_EXPR} DESC, file_path DESC",
    }

    def get_images(
        self,
        limit: int = 50,
        offset: int = 0,
        status: str | None = None,
        cleanup_class: str | None = None,
        sort: str = "path_asc",
    ) -> list[dict]:
        """Return paginated image records with all metadata.

        Args:
            limit: Max rows to return.
            offset: Row offset for pagination.
            status: Optional filter by status ('ok', 'error').
            cleanup_class: Optional filter by cleanup_class ('delete', 'review').
            sort: One of ``path_asc`` (default), ``path_desc``, ``newest``,
                ``oldest``, ``name_asc``, ``name_desc``.

        Returns:
            List of image metadata dicts.
        """
        conditions: list[str] = []
        params: list[object] = []
        if status is not None:
            conditions.append("status = ?")
            params.append(status)
        if cleanup_class is not None:
            conditions.append("cleanup_class = ?")
            params.append(cleanup_class)
        order_clause = self._GET_IMAGES_SORTS.get(sort, self._GET_IMAGES_SORTS["path_asc"])
        # All filter columns live on ``processed_images`` and the join key
        # ``file_path`` is the only column that collides with judge_scores,
        # so qualify each predicate with the ``pi.`` alias.
        joined_where = "WHERE " + " AND ".join(f"pi.{c}" for c in conditions) if conditions else ""
        # Sort clauses reference unambiguous columns (file_path resolves to
        # processed_images via the alias, processed_at and the LOWER()
        # variants only exist on processed_images).
        order_qualified = order_clause.replace("file_path", "pi.file_path").replace(
            "processed_at", "pi.processed_at"
        )
        query = (  # nosec B608
            "SELECT pi.file_path, pi.tags, pi.scene_summary, pi.processed_at, "
            "pi.status, pi.cleanup_class, pi.scene_category, pi.emotional_tone, "
            "pi.event_hint, pi.significance, pi.error_message, "
            "js.weighted_score, js.verdict, js.reason, pi.gps_lat, pi.gps_lon, "
            "pi.nearest_city, pi.nearest_region, pi.nearest_country, pi.image_date "
            "FROM processed_images pi "
            "LEFT JOIN judge_scores js ON js.file_path = pi.file_path "
            + joined_where  # nosec B608
            + f" ORDER BY {order_qualified} LIMIT ? OFFSET ?"  # nosec B608
        )
        params.extend([limit, offset])
        rows = self._conn.execute(query, params).fetchall()
        return [self._image_row_to_dict(r) for r in rows]

    def count_images(
        self,
        status: str | None = None,
        cleanup_class: str | None = None,
    ) -> int:
        """Count images matching optional filters."""
        conditions: list[str] = []
        params: list[object] = []
        if status is not None:
            conditions.append("status = ?")
            params.append(status)
        if cleanup_class is not None:
            conditions.append("cleanup_class = ?")
            params.append(cleanup_class)
        where = ("WHERE " + " AND ".join(conditions)) if conditions else ""
        query = "SELECT COUNT(*) FROM processed_images " + where  # nosec B608
        return self._conn.execute(query, params).fetchone()[0]

    def get_image(self, file_path: str) -> dict | None:
        """Return metadata for a single image, or None if not found.

        The join with ``judge_scores`` brings the weighted-judge score and
        verdict back so the review UI and dashboard click-through can show
        them on the per-image card without a follow-up request.
        """
        row = self._conn.execute(
            "SELECT pi.file_path, pi.tags, pi.scene_summary, pi.processed_at, "
            "pi.status, pi.cleanup_class, pi.scene_category, pi.emotional_tone, "
            "pi.event_hint, pi.significance, pi.error_message, "
            "js.weighted_score, js.verdict, js.reason, pi.gps_lat, pi.gps_lon, "
            "pi.nearest_city, pi.nearest_region, pi.nearest_country, pi.image_date "
            "FROM processed_images pi "
            "LEFT JOIN judge_scores js ON js.file_path = pi.file_path "
            "WHERE pi.file_path = ?",
            (file_path,),
        ).fetchone()
        if row is None:
            return None
        return self._image_row_to_dict(row)

    def get_known_file_path(self, file_path: str) -> str | None:
        """Return the stored path if known to tagging **or** judging, else None.

        ``processed_images`` (from ``run``) and ``judge_scores`` (from ``judge``)
        are independent: an image can be judged without ever being tagged. The
        webapp's thumbnail/original/open-in-photos endpoints use the HTTP value
        only as a lookup key and then read the DB-stored path, so resolving via
        either table lets a judged-but-untagged image still preview (previously
        only ``processed_images`` was consulted, so the Judge grid fell back to
        filename text for every untagged image).
        """
        row = self._conn.execute(
            "SELECT file_path FROM processed_images WHERE file_path = ? "
            "UNION SELECT file_path FROM judge_scores WHERE file_path = ? "
            "UNION SELECT file_path FROM image_embeddings WHERE file_path = ? "
            "LIMIT 1",
            (file_path, file_path, file_path),
        ).fetchone()
        return row[0] if row else None

    def update_image_tags(self, file_path: str, tags: list[str]) -> None:
        """Overwrite the tags list for an image."""
        with self._conn:  # a failed update must not keep the write lock
            self._conn.execute(
                "UPDATE processed_images SET tags = ? WHERE file_path = ?",
                (json.dumps(tags), file_path),
            )

    def capture_date_rows(self) -> list[tuple[str, str | None, str]]:
        """Every row's ``(file_path, image_date, media_type)``, ordered by path."""
        rows = self._conn.execute(
            "SELECT file_path, image_date, COALESCE(media_type, 'image') "
            "FROM processed_images ORDER BY file_path"
        ).fetchall()
        return [(r[0], r[1], r[2]) for r in rows]

    def update_image_dates(self, changes: list[tuple[str, str | None]]) -> None:
        """Set ``image_date`` for each ``(file_path, date)`` pair in one transaction.

        Only ``image_date`` is written: ``file_size``/``file_mtime`` stay as
        they are, so an incremental ``run`` still treats the files as done.
        """
        if not changes:
            return
        with self._conn:
            self._conn.executemany(
                "UPDATE processed_images SET image_date = ? WHERE file_path = ?",
                [(date, path) for path, date in changes],
            )

    def update_image_cleanup(self, file_path: str, cleanup_class: str | None) -> None:
        """Set or clear the cleanup_class for an image."""
        with self._conn:  # a failed update must not keep the write lock
            self._conn.execute(
                "UPDATE processed_images SET cleanup_class = ? WHERE file_path = ?",
                (cleanup_class, file_path),
            )

    _DELETE_BATCH_SIZE: int = 500
    _SATELLITE_DELETE_TABLES: tuple[tuple[str, str], ...] = (
        ("judge_scores", "file_path"),
        ("image_embeddings", "file_path"),
        ("event_members", "file_path"),
        ("dedup_members", "file_path"),
        ("faces", "image_path"),
        ("face_scanned_images", "image_path"),
    )

    def _delete_satellite_rows(self, paths: list[str]) -> None:
        """Remove orphaned rows for *paths* from satellite tables inside an active tx."""
        for start in range(0, len(paths), self._DELETE_BATCH_SIZE):
            chunk = paths[start : start + self._DELETE_BATCH_SIZE]
            placeholders = ",".join("?" * len(chunk))
            for table, col in self._SATELLITE_DELETE_TABLES:
                # The record of a quarantined copy stays: undo needs it.
                keep = " AND action IS NOT 'move'" if table == "dedup_members" else ""
                self._conn.execute(
                    f"DELETE FROM {table} WHERE {col} IN ({placeholders}){keep}",  # nosec B608
                    chunk,
                )
        # Prune parent events left empty and unresolved dedup groups left with <2 copies,
        # preserving groups that already have acted members (partial quarantine undo records).
        self._conn.execute(
            "DELETE FROM events WHERE id NOT IN (SELECT DISTINCT event_id FROM event_members)"
        )
        self._conn.execute(
            "DELETE FROM dedup_groups WHERE resolved_at IS NULL AND id NOT IN ("
            "  SELECT group_id FROM dedup_members GROUP BY group_id HAVING COUNT(*) >= 2"
            ") AND id NOT IN ("
            "  SELECT DISTINCT group_id FROM dedup_members WHERE action IS NOT NULL"
            ")"
        )
        self._conn.execute(
            "DELETE FROM dedup_members WHERE group_id NOT IN (SELECT id FROM dedup_groups)"
        )

    def delete_image(self, file_path: str) -> bool:
        """Delete a photo from ``processed_images`` and all satellite tables.

        Used by the Edit page after successfully removing the photo from
        Apple Photos so a re-scan does not re-process the now-trashed
        image and deleted photos never linger in search, events, dedup,
        faces, or judge views. Returns True if a row was deleted from
        ``processed_images``, False if the path was not present.
        """
        with self._conn:
            cur = self._conn.execute(
                "DELETE FROM processed_images WHERE file_path = ?",
                (file_path,),
            )
            self._delete_satellite_rows([file_path])
        return cur.rowcount > 0

    def iter_image_paths(self, batch_size: int = _DEFAULT_PATH_BATCH_SIZE) -> "Iterator[str]":
        """Yield every ``file_path`` from ``processed_images`` in batches.

        The drift-cleanup walk runs over a 22 k-row DB on the user's
        machine; pulling everything into a single Python list pays an
        unnecessary memory cost. A keyset cursor (``WHERE file_path >
        last_seen``) is used instead of ``LIMIT … OFFSET`` so each page
        costs O(log N) rather than a full or partial table scan, and rows
        cannot be skipped or repeated if concurrent deletes occur between
        pages (WAL mode, ``check_same_thread=False``).
        """
        last_path: str | None = None
        while True:
            if last_path is None:
                rows = self._conn.execute(
                    "SELECT file_path FROM processed_images ORDER BY file_path LIMIT ?",
                    (int(batch_size),),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT file_path FROM processed_images"
                    " WHERE file_path > ? ORDER BY file_path LIMIT ?",
                    (last_path, int(batch_size)),
                ).fetchall()
            if not rows:
                return
            for (path,) in rows:
                yield path
            if len(rows) < batch_size:
                return
            last_path = rows[-1][0]

    def delete_image_rows(self, paths: list[str]) -> int:
        """Bulk-delete rows from ``processed_images`` and satellite tables matching *paths*.

        Chunks deletes in batches of 500 inside a single transaction so large
        prunes stay well below SQLite's bind-variable limit and never leave
        orphaned rows in search/events/dedup/faces/judge tables. Returns the
        number of rows removed from ``processed_images``.
        """
        if not paths:
            return 0
        deleted = 0
        with self._conn:
            for start in range(0, len(paths), self._DELETE_BATCH_SIZE):
                chunk = paths[start : start + self._DELETE_BATCH_SIZE]
                placeholders = ",".join("?" * len(chunk))
                cur = self._conn.execute(
                    f"DELETE FROM processed_images WHERE file_path IN ({placeholders})",  # nosec B608
                    chunk,
                )
                deleted += cur.rowcount
            self._delete_satellite_rows(paths)
        return deleted

    @staticmethod
    def _image_row_to_dict(row: tuple) -> dict:
        """Convert a processed_images SELECT row to a metadata dict.

        ``tags`` is returned as a parsed list of strings; iterating it as
        ``for t in row['tags']`` yields tag values, not characters. The
        legacy ``tags_list`` alias is kept for any callers that already
        depend on it.
        """
        file_path: str = row[0]
        tags_raw: str | None = row[1]
        try:
            tags_list: list[str] = json.loads(tags_raw) if tags_raw else []
        except (json.JSONDecodeError, TypeError):
            tags_list = []
        weighted_raw = row[11] if len(row) > 11 else None
        return {
            "file_path": file_path,
            "file_name": Path(file_path).name,
            "tags": tags_list,
            "tags_list": tags_list,
            "scene_summary": row[2],
            "processed_at": row[3],
            "status": row[4],
            "cleanup_class": row[5],
            "scene_category": row[6],
            "emotional_tone": row[7],
            "event_hint": row[8],
            "significance": row[9],
            "error_message": row[10] if len(row) > 10 else None,
            # Pulled from the optional LEFT JOIN with judge_scores. These
            # are ``None`` for any image that has not been judged yet.
            "judge_score": int(round(float(weighted_raw))) if weighted_raw is not None else None,
            "judge_verdict": row[12] if len(row) > 12 else None,
            "judge_reason": row[13] if len(row) > 13 else None,
            "gps_lat": row[14] if len(row) > 14 else None,
            "gps_lon": row[15] if len(row) > 15 else None,
            "nearest_city": row[16] if len(row) > 16 else None,
            "nearest_region": row[17] if len(row) > 17 else None,
            "nearest_country": row[18] if len(row) > 18 else None,
            "image_date": row[19] if len(row) > 19 else None,
        }

    def is_fresh(self, file_path: Path) -> bool:
        """Return True if DB has a row for this file and size/mtime still match."""
        row = self._conn.execute(
            "SELECT file_size, file_mtime FROM processed_images WHERE file_path = ?",
            (str(file_path),),
        ).fetchone()
        if row is None:
            return False
        try:
            stat = file_path.stat()
        except OSError:
            return False
        return row[0] == stat.st_size and row[1] == stat.st_mtime

    def get_cached_result(self, file_path: Path) -> ImageResult | None:
        """Return an ImageResult built from the stored DB row, or None if not found."""
        row = self._conn.execute(
            """
            SELECT tags, scene_summary, status, error_message,
                   scene_category, emotional_tone, cleanup_class,
                   has_text, text_summary, event_hint, significance,
                   phash, media_type, duration_sec,
                   image_date, gps_lat, gps_lon, nearest_city, nearest_region,
                   nearest_country, nearest_country_code
            FROM processed_images
            WHERE file_path = ?
            """,
            (str(file_path),),
        ).fetchone()
        if row is None:
            return None
        (
            tags_raw,
            scene_summary,
            status,
            error_message,
            scene_category,
            emotional_tone,
            cleanup_class,
            has_text_int,
            text_summary,
            event_hint,
            significance,
            phash,
            media_type,
            duration_sec,
            image_date,
            gps_lat,
            gps_lon,
            nearest_city,
            nearest_region,
            nearest_country,
            nearest_country_code,
        ) = row
        try:
            tags: list[str] = json.loads(tags_raw) if tags_raw else []
        except (json.JSONDecodeError, TypeError):
            tags = []
        return ImageResult(
            file_path=str(file_path),
            file_name=file_path.name,
            tags=tags,
            scene_summary=scene_summary,
            processing_status=status if status is not None else "ok",
            error_message=error_message,
            scene_category=scene_category,
            emotional_tone=emotional_tone,
            cleanup_class=cleanup_class,
            has_text=bool(has_text_int),
            text_summary=text_summary,
            event_hint=event_hint,
            significance=significance,
            phash=phash,
            media_type=media_type or "image",
            duration_sec=duration_sec,
            image_date=image_date,
            gps_lat=gps_lat,
            gps_lon=gps_lon,
            nearest_city=nearest_city,
            nearest_region=nearest_region,
            nearest_country=nearest_country,
            nearest_country_code=nearest_country_code,
        )

    def is_complete_cached(self, file_path: Path) -> bool:
        """Return True if the DB has a fresh, successful row with non-empty tags.

        Combines the freshness (size+mtime), status, and non-empty-tags checks
        into a single query so the skip decision costs one SELECT plus one
        ``stat()`` — the fast path used by ``run --skip-existing`` to bypass
        EXIF, geocoding, and write-back for already-processed photos.
        """
        row = self._conn.execute(
            "SELECT file_size, file_mtime, status, tags FROM processed_images WHERE file_path = ?",
            (str(file_path),),
        ).fetchone()
        if row is None:
            return False
        size, mtime, status, tags_raw = row
        if status != "ok":
            return False
        try:
            tags: list[str] = json.loads(tags_raw) if tags_raw else []
        except (json.JSONDecodeError, TypeError):
            tags = []
        if not tags:
            return False
        try:
            stat = file_path.stat()
        except OSError:
            return False
        return size == stat.st_size and mtime == stat.st_mtime

    def has_usable_model_result(self, file_path: Path) -> bool:
        """Return True if the DB has a fresh row with non-empty tags.

        A tags value that is not valid JSON is treated as no tags, so a row
        with a corrupt tags blob is reported as not usable (returns False)
        rather than raising.
        """
        if not self.is_fresh(file_path):
            return False
        row = self._conn.execute(
            "SELECT tags FROM processed_images WHERE file_path = ?",
            (str(file_path),),
        ).fetchone()
        if row is None:
            return False
        try:
            tags: list[str] = json.loads(row[0]) if row[0] else []
        except (json.JSONDecodeError, TypeError):
            tags = []  # malformed JSON -> treat as no tags
        return len(tags) > 0

    def update_missing_fields(self, file_path: Path, result: ImageResult) -> None:
        """Update only NULL columns from result.

        ``has_text`` additionally treats 0 as unset (it can be upgraded
        0 -> 1 but never downgraded). Other existing non-null values are
        never overwritten.

        ``gps_lat``/``gps_lon`` ride along on the same COALESCE rule: this is
        the ``run --resume-from-db`` path, which re-reads EXIF without calling
        the model, so it is how a library processed before migration v14
        back-fills its coordinates.
        """
        with self._conn:
            self._conn.execute(
                """
                UPDATE processed_images SET
                    scene_summary  = COALESCE(scene_summary,  ?),
                    scene_category = COALESCE(scene_category, ?),
                    emotional_tone = COALESCE(emotional_tone, ?),
                    cleanup_class  = COALESCE(cleanup_class,  ?),
                    has_text       = CASE WHEN has_text = 0 OR has_text IS NULL
                                          THEN ? ELSE has_text END,
                    text_summary   = COALESCE(text_summary,   ?),
                    event_hint     = COALESCE(event_hint,     ?),
                    significance   = COALESCE(significance,   ?),
                    gps_lat        = COALESCE(gps_lat,        ?),
                    gps_lon        = COALESCE(gps_lon,        ?),
                    nearest_country_code = COALESCE(nearest_country_code, ?)
                WHERE file_path = ?
                """,
                (
                    result.scene_summary,
                    result.scene_category,
                    result.emotional_tone,
                    result.cleanup_class,
                    1 if result.has_text else 0,
                    result.text_summary,
                    result.event_hint,
                    result.significance,
                    result.gps_lat,
                    result.gps_lon,
                    result.nearest_country_code,
                    str(file_path),
                ),
            )
