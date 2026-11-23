create table if not exists esurat.arsip_surat (
    riwayat_id bigint primary key
        references esurat.riwayat_surat(id) on delete cascade,
    filename text not null,
    mimetype text not null,
    content bytea not null,
    sha256 text not null,
    created_at timestamptz not null default current_timestamp
);

create index if not exists ix_arsip_surat_created
    on esurat.arsip_surat(created_at desc);

alter table esurat.arsip_surat enable row level security;
revoke all on table esurat.arsip_surat from public, anon, authenticated, service_role;
