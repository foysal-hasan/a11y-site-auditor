"""Accessibility auditor: sites, their audits, files and findings, visible only to their organization."""

from alembic import op

revision = "a11y_site_auditor_01"
down_revision = "0001"

TABLES = ("sites", "audits", "files", "findings", "decisions")


def upgrade() -> None:
    op.execute("""
    CREATE TABLE a11y_site_auditor_sites (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        name text NOT NULL
    );
    CREATE UNIQUE INDEX ON a11y_site_auditor_sites (org_id, lower(name));

    CREATE TABLE a11y_site_auditor_audits (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        site_id uuid NOT NULL REFERENCES a11y_site_auditor_sites ON DELETE CASCADE,
        lang text,
        upload bytea,  -- Only until its files are saved.
        characters int NOT NULL,
        status text NOT NULL DEFAULT 'checking' CHECK (status IN ('checking', 'ready', 'failed')),
        error text,
        problems text[] NOT NULL DEFAULT '{}',
        page_count int NOT NULL DEFAULT 0,
        failures int NOT NULL DEFAULT 0,
        to_review int NOT NULL DEFAULT 0,
        created_by text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE INDEX ON a11y_site_auditor_audits (org_id, id DESC);
    CREATE INDEX ON a11y_site_auditor_audits (site_id, id DESC);

    CREATE TABLE a11y_site_auditor_files (
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        audit_id uuid NOT NULL REFERENCES a11y_site_auditor_audits ON DELETE CASCADE,
        name text NOT NULL,
        is_style boolean NOT NULL,
        content text NOT NULL,
        checked boolean NOT NULL DEFAULT false,
        PRIMARY KEY (audit_id, name)
    );
    CREATE INDEX ON a11y_site_auditor_files (org_id);

    CREATE TABLE a11y_site_auditor_findings (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        audit_id uuid NOT NULL REFERENCES a11y_site_auditor_audits ON DELETE CASCADE,
        fingerprint text NOT NULL,
        rule text NOT NULL,
        page text NOT NULL,
        line int NOT NULL,
        start int NOT NULL,
        snippet text NOT NULL,
        message text NOT NULL,
        review boolean NOT NULL,
        data jsonb NOT NULL,
        patch jsonb,
        ai_status text NOT NULL DEFAULT 'none' CHECK (ai_status IN ('none', 'working', 'ready', 'failed')),
        ai_run int NOT NULL DEFAULT 0,
        ai_error text,
        advice jsonb
    );
    CREATE INDEX ON a11y_site_auditor_findings (org_id);
    CREATE INDEX ON a11y_site_auditor_findings (audit_id, fingerprint);
    CREATE INDEX ON a11y_site_auditor_findings (audit_id, id);

    -- A decision belongs to the site, so it also counts for later audits. No reason means that it was reopened.
    CREATE TABLE a11y_site_auditor_decisions (
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        site_id uuid NOT NULL REFERENCES a11y_site_auditor_sites ON DELETE CASCADE,
        fingerprint text NOT NULL,
        reason text,
        decided_by text NOT NULL,
        decided_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (site_id, fingerprint)
    );
    CREATE INDEX ON a11y_site_auditor_decisions (org_id);
    """)
    for table in TABLES:
        op.execute(f"""
        ALTER TABLE a11y_site_auditor_{table} ENABLE ROW LEVEL SECURITY;
        CREATE POLICY own_organization ON a11y_site_auditor_{table} TO app
            USING (org_id = nullif(current_setting('app.org_id', true), '')::uuid)
            WITH CHECK (org_id = nullif(current_setting('app.org_id', true), '')::uuid);
        """)


def downgrade() -> None:
    op.execute(f"DROP TABLE {', '.join(f'a11y_site_auditor_{t}' for t in reversed(TABLES))}")
