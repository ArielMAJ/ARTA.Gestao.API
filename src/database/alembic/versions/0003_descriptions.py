"""The descriptions of the suggested fields, now shown to people, in a formal wording"""

import json

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

NEW = {
    "Número da assistência": "Número do atendimento informado pela assistência",
    "Número da autorização de cada serviço": "Número da autorização do serviço",
    "Sem o de terra": "Quilometragem em estrada pavimentada",
    "Estrada de chão": "Quilometragem em estrada não pavimentada",
    "HT no caderno": "Horas de trabalho no local. Sigla: HT",
    "HP no caderno": "Horas de espera. Sigla: HP",
    "Patins, resgate, bateria, pneu, pane seca": "Natureza do atendimento, como patins, resgate, bateria, pneu ou pane seca",
}


def _change(texts: dict[str, str]) -> None:
    """Only the ones that nobody of the company changed."""
    connection = op.get_bind()
    rows = connection.execute(sa.text("SELECT id, fields FROM forms")).all()
    for form_id, fields in rows:
        changed = [
            {**field, "help": texts.get(field.get("help", ""), field.get("help", ""))}
            for field in fields
        ]
        if changed != fields:
            connection.execute(
                sa.text(
                    "UPDATE forms SET fields = CAST(:fields AS jsonb) WHERE id = :id"
                ),
                {"fields": json.dumps(changed), "id": form_id},
            )


def upgrade() -> None:
    _change(NEW)


def downgrade() -> None:
    _change({new: old for old, new in NEW.items()})
