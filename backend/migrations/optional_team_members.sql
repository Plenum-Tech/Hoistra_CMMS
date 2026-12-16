-- OPTIONAL. Lets the CMMS record which people belong to which team (a team is a group user,
-- plenum_cafm.users.is_group = true). Without this table the CMMS still lists teams and assigns work
-- orders to them; only "who is in which team" cannot be saved.
--
-- Additive only: creates one table, touches no existing table or row. Run it by hand, once,
-- after reading it. The CMMS never runs it itself.
SET lock_timeout = '5s';
CREATE TABLE IF NOT EXISTS plenum_cafm.user_group_members (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    group_user_id  uuid NOT NULL,
    user_id        uuid NOT NULL,
    created_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (group_user_id, user_id)
);
CREATE INDEX IF NOT EXISTS ix_user_group_members_user ON plenum_cafm.user_group_members (user_id);
