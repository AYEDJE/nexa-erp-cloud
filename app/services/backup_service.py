"""Sauvegarde et restauration des données d'une entreprise.

La sauvegarde part du schéma SQLAlchemy : une nouvelle colonne est donc incluse d'office, et une nouvelle
table doit être classée ci-dessous (un test échoue sinon).
"""
import base64
import binascii
import hashlib
import json
import os
import re
import secrets
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from sqlalchemy import JSON, Boolean, DateTime, Enum, Float, Integer, delete, insert, select, text, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

import app.models.activity  # noqa: F401
import app.models.client  # noqa: F401
import app.models.company  # noqa: F401
import app.models.invoice  # noqa: F401
import app.models.meeting  # noqa: F401
import app.models.purchase  # noqa: F401
import app.models.rbac  # noqa: F401
import app.models.room  # noqa: F401
import app.models.security  # noqa: F401
import app.models.treasury  # noqa: F401
from app.core.database import Base, CentralSessionLocal
from app.core.security import get_password_hash, normalize_email
from app.models.audit import AuditLogORM
from app.models.product import ProductORM
from app.models.tenant_registry import TenantUserRegistryORM
from app.models.user import UserORM
from app.models.warehouse import WarehouseORM

FORMAT_VERSION = "3.0.0"

# Remises exactement dans l'état de la sauvegarde, après accord explicite si des données seraient perdues.
REPLACED = {
    "clients", "products", "warehouses", "stock_movements", "suppliers", "purchase_orders", "purchase_order_lines",
    "invoices", "invoice_items", "cash_accounts", "cash_movements", "company_profiles", "roles", "permissions",
    "security_policies", "rooms", "room_members", "room_messages", "room_files", "room_invitations",
    "room_activities", "room_live_meetings", "room_live_meeting_members",
}
# Jamais effacées ni modifiées : seules les lignes absentes sont rajoutées.
JOURNALS = {"audit_logs", "access_logs", "security_alerts", "security_notifications"}
# Secrets et état technique des connexions : volontairement hors de la sauvegarde.
EXCLUDED = {"user_sessions", "login_attempts", "password_history", "user_devices"}
# « users » est à part : un compte existant n'est jamais modifié, un compte absent est recréé sans mot de passe.
USER_SECRETS = {
    "hashed_password", "two_factor_secret", "backup_codes", "is_two_factor_enabled", "failed_login_attempts", "locked_until",
}
SAVED = REPLACED | JOURNALS | {"users"}
USER_REFERENCES = {"user_id", "created_by", "uploaded_by", "invited_by"}

_STORAGE_NAME = re.compile(r"[0-9a-f]{32}\.(pdf|png|jpg|jpeg|txt|docx)")


class RestoreNeedsConfirmation(Exception):
    """La restauration supprimerait ou modifierait des données présentes."""

    def __init__(self, changes: Dict[str, Dict[str, int]], confirm: str):
        super().__init__("Confirmation requise.")
        self.changes = changes
        self.confirm = confirm


def _max_files_bytes() -> int:
    return int(os.getenv("BACKUP_MAX_FILES_MB", "40")) * 1024 * 1024


def _tables() -> list:
    """Tables sauvegardées, parents avant enfants."""
    return [table for table in Base.metadata.sorted_tables if table.name in SAVED]


def _saved_columns(table) -> list:
    hidden = {"tenant_id"} | (USER_SECRETS if table.name == "users" else set())
    return [column for column in table.columns if column.name not in hidden]


# --- Empreinte -----------------------------------------------------------------------------------------------

def _plain(value: Any) -> Any:
    """Forme indépendante du trajet : un navigateur réécrit 1000.0 en 1000."""
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _digest(value: Any) -> str:
    raw = json.dumps(_plain(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _without_checksum(snapshot: Dict[str, Any]) -> Dict[str, Any]:
    metadata = {key: value for key, value in (snapshot.get("metadata") or {}).items() if key != "checksum"}
    return {**snapshot, "metadata": metadata}


def snapshot_checksum(snapshot: Dict[str, Any]) -> str:
    """Détecte un fichier abîmé. Ce n'est pas une signature : le contenu est validé séparément."""
    return _digest(_without_checksum(snapshot))


# --- Lecture -------------------------------------------------------------------------------------------------

def _start_transaction(db: Session, write: bool) -> None:
    """Toutes les tables doivent être lues au même instant."""
    db.rollback()
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text(f"SET TRANSACTION ISOLATION LEVEL {'SERIALIZABLE' if write else 'REPEATABLE READ'}"))
    else:
        db.execute(text("BEGIN IMMEDIATE" if write else "BEGIN"))


def _owned_by(table, tenant_id: str):
    if "tenant_id" in table.c:
        return table.c.tenant_id == tenant_id
    foreign_key = next(iter(table.foreign_keys))
    parent = foreign_key.column.table
    return foreign_key.parent.in_(select(parent.c.id).where(parent.c.tenant_id == tenant_id))


def _read(db: Session, table, tenant_id: str) -> List[Dict[str, Any]]:
    query = select(*_saved_columns(table)).where(_owned_by(table, tenant_id)).order_by(table.c.id)
    return [dict(row) for row in db.execute(query).mappings()]


def _encode(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    return getattr(value, "name", value)  # Enum


def _encode_rows(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [{key: _encode(value) for key, value in row.items()} for row in rows]


def _file_root(tenant_id: str) -> Path:
    from app.api.rooms import _file_root as room_file_root
    return room_file_root(tenant_id)


def create_tenant_backup_snapshot(tenant_id: str, db: Session, user_id: int = None) -> Dict[str, Any]:
    """Toutes les données de l'entreprise, pièces jointes comprises, sans mot de passe ni secret 2FA."""
    _start_transaction(db, write=False)
    tables = {table.name: _encode_rows(_read(db, table, tenant_id)) for table in _tables()}

    files, omitted, budget = {}, [], _max_files_bytes()
    root = _file_root(tenant_id)
    for record in tables["room_files"]:
        path = root / record["storage_name"]
        size = path.stat().st_size if path.is_file() else None
        if size is None or size > budget:
            omitted.append(record["original_name"])
            continue
        budget -= size
        files[record["storage_name"]] = base64.b64encode(path.read_bytes()).decode("ascii")

    snapshot = {
        "metadata": {
            "version": FORMAT_VERSION,
            "tenant_id": tenant_id,
            "created_at": datetime.utcnow().isoformat(),
            "passwords_included": False,
            "counts": {name: len(rows) for name, rows in tables.items()},
            "files_omitted": omitted,
        },
        "tables": tables,
        "files": files,
    }
    snapshot["metadata"]["checksum"] = snapshot_checksum(snapshot)

    db.add(AuditLogORM(
        tenant_id=tenant_id,
        user_id=user_id,
        action="BACKUP_EXPORT",
        resource="TENANT_DATABASE",
        details={
            "total_products": len(tables["products"]),
            "total_invoices": len(tables["invoices"]),
            "files_omitted": len(omitted),
            "checksum": snapshot["metadata"]["checksum"],
        },
    ))
    db.commit()
    return snapshot


# --- Validation du fichier -----------------------------------------------------------------------------------

def _decode(column, value: Any) -> Any:
    where = f"{column.table.name}.{column.name}"
    if value is None:
        if not column.nullable:
            raise ValueError(f"Valeur manquante : {where}.")
        return None
    kind = column.type
    if isinstance(kind, JSON):
        return value
    if isinstance(kind, Boolean):
        valid = isinstance(value, bool)
    elif isinstance(kind, (Integer, Float)):
        valid = isinstance(value, (int, float)) and not isinstance(value, bool)
        if column.primary_key or column.foreign_keys or column.name in USER_REFERENCES:
            valid = valid and isinstance(value, int) and value > 0
    else:
        valid = isinstance(value, str)
    try:
        if valid and isinstance(kind, DateTime):
            return datetime.fromisoformat(value)
        if valid and isinstance(kind, Enum):
            return kind.enum_class[value]
    except (KeyError, ValueError):
        valid = False
    if not valid:
        raise ValueError(f"Valeur invalide : {where}.")
    return value


def _decode_row(table, raw: Any) -> Dict[str, Any]:
    columns = {column.name: column for column in _saved_columns(table)}
    if not isinstance(raw, dict) or set(raw) - set(columns):
        raise ValueError(f"Colonne inattendue dans la table {table.name}.")
    row = {}
    for name, column in columns.items():
        if name in raw:
            row[name] = _decode(column, raw[name])
        else:  # colonne ajoutée à l'application après cette sauvegarde
            row[name] = _decode_default(column)
    return row


def _decode_default(column) -> Any:
    default = column.default
    if default is not None and default.is_scalar:
        return default.arg
    if column.nullable:
        return None
    if default is not None and default.is_callable:
        return default.arg(None)
    raise ValueError(f"Colonne absente de la sauvegarde : {column.table.name}.{column.name}.")


def _validated_tables(snapshot: Dict[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
    raw_tables = snapshot.get("tables")
    if not isinstance(raw_tables, dict) or set(raw_tables) != SAVED:
        raise ValueError("La liste des tables ne correspond pas à celle attendue.")
    rows, ids = {}, {}
    for table in _tables():
        if not isinstance(raw_tables[table.name], list):
            raise ValueError(f"Table illisible : {table.name}.")
        rows[table.name] = [_decode_row(table, raw) for raw in raw_tables[table.name]]
        ids[table.name] = {row["id"] for row in rows[table.name]}
        if len(ids[table.name]) != len(rows[table.name]):
            raise ValueError(f"Identifiant en double dans la table {table.name}.")
        for foreign_key in table.foreign_keys:
            parent = foreign_key.column.table.name
            if parent == "users":
                continue  # traité par _map_users
            for row in rows[table.name]:
                if row[foreign_key.parent.name] not in ids[parent]:
                    raise ValueError(f"Une ligne de {table.name} ne correspond à aucune ligne de {parent}.")
    for user in rows["users"]:
        user["email"] = normalize_email(user["email"])
        if user["user_type"] not in {"admin", "staff", "external"}:
            raise ValueError("Type de compte non autorisé dans la sauvegarde.")
    if len({user["email"] for user in rows["users"]}) != len(rows["users"]):
        raise ValueError("Compte en double dans la sauvegarde.")
    return rows


def _validated_files(snapshot: Dict[str, Any], rows: Dict[str, List[Dict[str, Any]]]) -> Dict[str, bytes]:
    sizes = {}
    for record in rows["room_files"]:
        # Ce nom devient un chemin sur le serveur : il ne doit jamais sortir du dossier de l'entreprise.
        if not _STORAGE_NAME.fullmatch(record["storage_name"]):
            raise ValueError("Nom de pièce jointe invalide.")
        sizes[record["storage_name"]] = record["size_bytes"]
    raw_files = snapshot.get("files")
    if not isinstance(raw_files, dict) or set(raw_files) - set(sizes):
        raise ValueError("Pièce jointe inattendue.")
    files = {}
    for name, encoded in raw_files.items():
        try:
            files[name] = base64.b64decode(encoded, validate=True)
        except (binascii.Error, TypeError, ValueError) as exc:
            raise ValueError("Pièce jointe illisible.") from exc
        if len(files[name]) != sizes[name]:
            raise ValueError("Pièce jointe incomplète.")
    return files


# --- Restauration --------------------------------------------------------------------------------------------

def _map_users(live: List[Dict[str, Any]], rows: Dict[str, List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """Rattache les données aux comptes présents (même e-mail) et retourne les comptes à recréer."""
    live_ids = {normalize_email(user["email"]): user["id"] for user in live}
    taken = set(live_ids.values())
    referenced = [row[name] for table in rows.values() for row in table for name in USER_REFERENCES & set(row) if row[name]]
    next_id = max([0, *taken, *referenced, *(user["id"] for user in rows["users"])]) + 1
    mapping, missing = {}, []
    for user in rows["users"]:
        if user["email"] in live_ids:
            mapping[user["id"]] = live_ids[user["email"]]
            continue
        new_id = user["id"]
        if new_id in taken:
            new_id, next_id = next_id, next_id + 1
        taken.add(new_id)
        mapping[user["id"]] = new_id
        missing.append({**user, "id": new_id})
    for table in _tables():
        for name in USER_REFERENCES & set(table.c.keys()):
            for row in rows[table.name]:
                if row[name] is None:
                    continue
                if row[name] not in mapping:
                    # Compte déjà absent lors de la sauvegarde : ne jamais l'attribuer à quelqu'un d'autre.
                    if table.c[name].nullable:
                        row[name] = None
                        continue
                    mapping[row[name]], next_id = next_id, next_id + 1
                row[name] = mapping[row[name]]
    return missing


def _changes(live: Dict[str, List[dict]], rows: Dict[str, List[dict]]) -> Dict[str, Dict[str, int]]:
    result = {}
    for name in sorted(REPLACED):
        current = {row["id"]: _digest(_encode_rows([row])) for row in live[name]}
        target = {row["id"]: _digest(_encode_rows([row])) for row in rows[name]}
        counts = {
            "added": len(target.keys() - current.keys()),
            "changed": sum(1 for key in target.keys() & current.keys() if target[key] != current[key]),
            "removed": len(current.keys() - target.keys()),
        }
        if any(counts.values()):
            result[name] = counts
    return result


def _insert_rows(db: Session, table, rows: List[Dict[str, Any]]) -> None:
    if not rows:
        return
    db.execute(insert(table), rows)
    if db.get_bind().dialect.name == "postgresql":
        # Sans cela, la prochaine création reprendrait un identifiant déjà rétabli.
        schema = (db.get_bind().get_execution_options().get("schema_translate_map") or {}).get(None) or "public"
        name = f'"{schema}"."{table.name}"'
        db.execute(text(f"SELECT setval(pg_get_serial_sequence(:name, 'id'), (SELECT max(id) FROM {name}))"), {"name": name})


def _restore_journal(db: Session, table, tenant_id: str, rows: List[Dict[str, Any]]) -> int:
    def content(row):
        return _digest(_encode_rows([{key: value for key, value in row.items() if key != "id"}]))

    present = _read(db, table, tenant_id)
    known = Counter(content(row) for row in present)
    taken = {row["id"] for row in present}
    next_id = max([0, *taken, *(row["id"] for row in rows)]) + 1
    missing = []
    for row in rows:
        key = content(row)
        if known[key]:
            known[key] -= 1
            continue
        if row["id"] in taken:
            row, next_id = {**row, "id": next_id}, next_id + 1
        taken.add(row["id"])
        missing.append({**row, "tenant_id": tenant_id})
    _insert_rows(db, table, missing)
    return len(missing)


def _recreate_users(db: Session, tenant_id: str, users: List[Dict[str, Any]], role_ids: set) -> None:
    table = UserORM.__table__
    defaults = {name: _decode_default(table.c[name]) for name in USER_SECRETS - {"hashed_password"}}
    _insert_rows(db, table, [{
        **user,
        **defaults,
        "tenant_id": tenant_id,
        "role_id": user["role_id"] if user["role_id"] in role_ids else None,
        # Mot de passe inconnu de tous : le titulaire passe par « Mot de passe oublié ».
        "hashed_password": get_password_hash(secrets.token_urlsafe(32)),
    } for user in users])


def _write_files(tenant_id: str, files: Dict[str, bytes]) -> None:
    root = _file_root(tenant_id)
    for name, content in files.items():
        path = root / name
        if path.is_file():
            if path.read_bytes() != content:
                raise ValueError("Une pièce jointe présente sur le serveur diffère de la sauvegarde.")
            continue
        root.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)


def _register_logins(tenant_id: str, users: List[Dict[str, Any]]) -> None:
    """La connexion retrouve l'entreprise grâce au registre central."""
    central = CentralSessionLocal()
    try:
        known = {row.email for row in central.query(TenantUserRegistryORM).filter_by(tenant_id=tenant_id)}
        for user in users:
            email = normalize_email(user["email"])
            if email not in known:
                central.add(TenantUserRegistryORM(tenant_id=tenant_id, email=email, is_active=bool(user["is_active"])))
        central.commit()
    finally:
        central.close()


def restore_tenant_from_snapshot(
    snapshot: Dict[str, Any], target_tenant_id: str, db: Session, user_id: int = None, confirm: Optional[str] = None,
) -> Dict[str, Any]:
    """Tout ou rien : la base est relue avant validation et doit correspondre exactement au fichier."""
    metadata = snapshot.get("metadata")
    if not isinstance(metadata, dict) or not metadata.get("tenant_id"):
        raise ValueError("Snapshot invalide : métadonnées manquantes.")
    major = str(metadata.get("version")).split(".")[0]
    if major not in {"2", "3"}:
        raise ValueError("Version de sauvegarde non prise en charge.")
    expected = legacy_checksum(snapshot) if major == "2" else snapshot_checksum(snapshot)
    if metadata.get("checksum") != expected:
        raise ValueError("Intégrité refusée : l'empreinte de la sauvegarde ne correspond pas.")
    if metadata["tenant_id"] != target_tenant_id:
        raise ValueError("Cette sauvegarde appartient à une autre entreprise et ne peut pas être restaurée ici.")
    if major == "2":
        return _restore_legacy(snapshot, target_tenant_id, db, user_id)

    rows = _validated_tables(snapshot)
    files = _validated_files(snapshot, rows)
    try:
        return _apply(rows, files, target_tenant_id, db, user_id, confirm)
    except SQLAlchemyError as exc:
        raise ValueError("La base a refusé l'opération ; aucune donnée n'a été modifiée. Réessayez.") from exc
    finally:
        db.rollback()  # sans effet après un commit


def _apply(rows, files, tenant_id: str, db: Session, user_id: Optional[int], confirm: Optional[str]) -> Dict[str, Any]:
    _start_transaction(db, write=True)
    tables = {table.name: table for table in _tables()}
    live = {name: _read(db, table, tenant_id) for name, table in tables.items() if name not in JOURNALS}
    missing_users = _map_users(live["users"], rows)

    changes = _changes(live, rows)
    if any(count["changed"] or count["removed"] for count in changes.values()):
        # L'accord porte sur ce fichier et sur l'état présent : si l'un change, il faut le redemander.
        token = _digest([{n: _encode_rows(live[n]) for n in sorted(REPLACED)}, {n: _encode_rows(rows[n]) for n in sorted(REPLACED)}])
        if confirm != token:
            raise RestoreNeedsConfirmation(changes, token)

    old_roles = {role["id"]: role["name"] for role in live["roles"]}
    new_roles = {role["name"]: role["id"] for role in rows["roles"]}
    for table in reversed(list(tables.values())):
        if table.name in REPLACED:
            db.execute(delete(table).where(_owned_by(table, tenant_id)))
    _recreate_users(db, tenant_id, missing_users, set(new_roles.values()))
    for user in live["users"]:
        role_id = new_roles.get(old_roles.get(user["role_id"]))
        if role_id != user["role_id"]:
            db.execute(update(UserORM.__table__).where(UserORM.__table__.c.id == user["id"]).values(role_id=role_id))

    restored = {}
    for name, table in tables.items():
        if name in JOURNALS:
            restored[name] = _restore_journal(db, table, tenant_id, rows[name])
        elif name in REPLACED:
            owner = {"tenant_id": tenant_id} if "tenant_id" in table.c else {}
            _insert_rows(db, table, [{**row, **owner} for row in rows[name]])
            restored[name] = len(rows[name])
    restored["users"] = len(missing_users)

    for name in REPLACED:
        saved = sorted(rows[name], key=lambda row: row["id"])
        if _digest(_encode_rows(_read(db, tables[name], tenant_id))) != _digest(_encode_rows(saved)):
            raise ValueError(f"Contrôle final en échec sur {name} ; aucune donnée n'a été modifiée.")

    _write_files(tenant_id, files)
    root = _file_root(tenant_id)
    files_missing = [r["original_name"] for r in rows["room_files"] if not (root / r["storage_name"]).is_file()]
    db.add(AuditLogORM(
        tenant_id=tenant_id,
        user_id=user_id,
        action="BACKUP_RESTORE",
        resource="TENANT_DATABASE",
        details={"restored": restored, "changes": changes, "files_missing": len(files_missing)},
    ))
    db.commit()
    _register_logins(tenant_id, rows["users"])
    return {
        "status": "success",
        "target_tenant_id": tenant_id,
        "restored_elements": restored,
        "changes": changes,
        "accounts_to_reset": [user["email"] for user in missing_users],
        "files_missing": files_missing,
    }


# --- Anciens fichiers (format 2) -----------------------------------------------------------------------------

def legacy_checksum(snapshot: Dict[str, Any]) -> str:
    """Empreinte du format 2, en rétablissant les décimales retirées par le navigateur."""
    clone = _without_checksum(snapshot)
    for section, names in {
        "products": ("price",), "invoices": ("total_ht", "tax_amount", "total_ttc"), "stock_movements": ("quantity",),
    }.items():
        clone[section] = [
            {key: float(value) if key in names and isinstance(value, int) else value for key, value in row.items()}
            for row in snapshot.get(section) or []
        ]
    raw = json.dumps(clone, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _restore_legacy(snapshot: Dict[str, Any], tenant_id: str, db: Session, user_id: Optional[int]) -> Dict[str, Any]:
    """Ce format ne contient ni lignes de facture ni clients : seuls produits et entrepôts absents sont rajoutés."""
    restored = {"products": 0, "warehouses": 0}
    for section, model, key, fields in (
        ("products", ProductORM, "name", ("name", "description", "price", "stock")),
        ("warehouses", WarehouseORM, "code", ("name", "code", "location")),
    ):
        for row in snapshot.get(section) or []:
            if db.query(model).filter(model.tenant_id == tenant_id, getattr(model, key) == row[key]).first():
                continue
            db.add(model(tenant_id=tenant_id, **{field: row.get(field) for field in fields}))
            restored[section] += 1
    ignored = {name: len(snapshot.get(name) or []) for name in ("invoices", "stock_movements", "users")}
    ignored = {name: count for name, count in ignored.items() if count}
    db.add(AuditLogORM(
        tenant_id=tenant_id, user_id=user_id, action="BACKUP_RESTORE", resource="TENANT_DATABASE",
        details={"format": 2, "restored": restored, "not_restored": ignored},
    ))
    db.commit()
    return {"status": "partial", "target_tenant_id": tenant_id, "restored_elements": restored, "not_restored": ignored}
