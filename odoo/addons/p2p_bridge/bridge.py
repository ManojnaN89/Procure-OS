"""Publish immutable feed boundaries and expose a company-scoped JSON-2 interface."""

from uuid import uuid4

from odoo import api, fields, models
from odoo.exceptions import AccessError

from .projection import KEYS, FeedProblem, Projection, canonical, changes


class FeedHead(models.Model):
    _name = "p2p.feed.head"
    _description = "Serialized ERP feed publication"

    company_id = fields.Many2one("res.company", required=True, ondelete="cascade")
    entity = fields.Char(required=True)
    publication = fields.Integer(default=0)
    revision_id = fields.Many2one("p2p.feed.revision", ondelete="set null")
    _key = models.Constraint("unique(company_id, entity)", "The company feed already exists.")


class FeedRevision(models.Model):
    _name = "p2p.feed.revision"
    _description = "Immutable canonical ERP snapshot"

    head_id = fields.Many2one("p2p.feed.head", required=True, index=True, ondelete="cascade")
    token = fields.Char(required=True, index=True)
    snapshot_at = fields.Char()
    snapshot = fields.Json(required=True)
    _key = models.Constraint("unique(token)", "The feed revision already exists.")


class Bridge(models.AbstractModel):
    _name = "p2p.bridge"
    _description = "Company-scoped bridge for the P2P integration"

    def _scope(self, company_id, tenant=None):
        user = self.env.user
        if (
            type(company_id) is not int
            or not user.has_group("p2p_bridge.group_bridge")
            or user.company_id.id != company_id
            or user.company_ids.ids != [company_id]
        ):
            raise AccessError("The integration is not allowed to use that company.")
        company = user.company_id
        if tenant is not None and tenant != company.p2p_tenant:
            raise AccessError("The integration is not allowed to use that tenant.")
        env = self.with_context({"allowed_company_ids": [company_id], "lang": "en_US", "tz": "Asia/Kolkata"}).sudo().env
        return env, {"database": env.cr.dbname, "company_id": company_id}

    @api.model
    def probe(self, company_id):
        env, scope = self._scope(company_id)
        heads = env["p2p.feed.head"].search([("company_id", "=", company_id)])
        projection = Projection(env)
        entities = []
        for entity in heads.mapped("entity"):
            if entity in KEYS:
                canonical(entity, getattr(projection, entity)())
                entities.append(entity)
        return {**scope, "ok": set(entities) == set(KEYS), "entities": entities}

    @api.model
    def feed_page(self, company_id, entity, after, upper, position, limit):
        env, scope = self._scope(company_id)
        envelope = {**scope, "entity": entity}
        if entity not in KEYS:
            return {**envelope, "error": "missing"}
        if type(limit) is not int or not 1 <= limit <= 1000 or not isinstance(position, str):
            return {**envelope, "error": "cursor"}
        head = env["p2p.feed.head"].search([("company_id", "=", company_id), ("entity", "=", entity)])
        if not head:
            return {**envelope, "error": "missing"}
        revisions = env["p2p.feed.revision"]
        previous = revisions.search([("head_id", "=", head.id), ("token", "=", after)]) if after else revisions
        if after and not previous:
            return {**envelope, "error": "cursor"}
        try:
            if upper is None:
                boundary = self._publish(env, head, entity)
            else:
                boundary = revisions.search([("head_id", "=", head.id), ("token", "=", upper)])
            if not boundary or previous.id and previous.id > boundary.id:
                return {**envelope, "error": "cursor"}
            delta = (
                changes(entity, previous.snapshot or {}, boundary.snapshot or {})
                if previous
                else boundary.snapshot or {}
            )
        except FeedProblem as exc:
            return {**envelope, "error": str(exc)}
        if position and position not in delta:
            return {**envelope, "error": "cursor"}
        keys = sorted(key for key in delta if key > position)[: limit + 1]
        rows = [{"key": key, "row": delta[key]} for key in keys[:limit]]
        return {
            **envelope,
            "upper": boundary.token,
            "snapshot_at": boundary.snapshot_at or None,
            "count": len(rows),
            "total": len(delta),
            "rows": rows,
            "done": len(keys) <= limit,
        }

    def _publish(self, env, head, entity):
        # Odoo's repeatable-read transaction retries on a concurrent UPDATE of this row. No
        # writer can publish a snapshot taken before an already-published snapshot.
        head.write({"publication": head.publication + 1})
        pinned = env.company.p2p_snapshot_at
        current = head.revision_id
        if pinned and current and current.snapshot_at == pinned:
            return current
        snapshot = canonical(entity, getattr(Projection(env), entity)())
        if current and current.snapshot == snapshot and current.snapshot_at == pinned:
            return current
        revision = env["p2p.feed.revision"].create(
            {
                "head_id": head.id,
                "token": uuid4().hex,
                "snapshot": snapshot,
                "snapshot_at": pinned,
            }
        )
        head.write({"revision_id": revision.id})
        return revision

    def _freeze_replay_export(self, stamp):
        """Materialize every feed in the owner's dated source transaction."""
        env = self.env
        env.company.write({"p2p_snapshot_at": stamp})
        for head in env["p2p.feed.head"].search([("company_id", "=", env.company.id)]):
            self._publish(env, head, head.entity)

    @api.model
    def lookup_po(self, company_id, tenant, number, version, document):
        from .purchase import Mirror  # keeps the connector service distinct from feed publication

        env, scope = self._scope(company_id, tenant)
        return {**scope, **Mirror(env, tenant, number, version, document).lookup()}

    @api.model
    def mirror_po(self, company_id, tenant, number, version, document):
        from .purchase import Mirror

        env, scope = self._scope(company_id, tenant)
        return {**scope, **Mirror(env, tenant, number, version, document).write()}
