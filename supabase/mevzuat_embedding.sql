-- JurisPath: mevzuat_maddeleri için embedding tablosu ve hibrit arama (tam metin + vektör).
-- Önce mevzuat_maddeleri.sql ve mevzuat_arama_metin.sql çalışmış olmalı.
-- Supabase Dashboard > SQL Editor'da çalıştırın (tekrar çalıştırmak güvenlidir).
-- Parçaları jurispath-backend/embed_ingest.py service_role anahtarıyla yazar.
-- Eski kanun_maddeleri tablosuna dokunmaz.

begin;

-- pgvector zaten kuruluysa (hangi şemada olursa olsun) olduğu gibi kalır.
create extension if not exists vector with schema extensions;
set local search_path = public, extensions;

create table if not exists public.mevzuat_parcalar (
  madde_id      bigint      not null references public.mevzuat_maddeleri (id) on delete cascade,
  parca_no      integer     not null check (parca_no >= 1),
  metin         text        not null,
  embedding     vector(1024) not null,   -- text-embedding-3-large, dimensions=1024
  content_hash  text        not null,    -- model + boyut + embed edilen metin; değişmeyen yeniden embedlenmez
  updated_at    timestamptz not null default now(),
  primary key (madde_id, parca_no)
);

create index if not exists mevzuat_parcalar_embedding_idx
  on public.mevzuat_parcalar using hnsw (embedding vector_cosine_ops);

drop trigger if exists mevzuat_parcalar_touch on public.mevzuat_parcalar;
create trigger mevzuat_parcalar_touch before update on public.mevzuat_parcalar
  for each row execute function public.mevzuat_maddeleri_touch();

-- Yetkiler: istemciler yalnız okur; yazma yalnız service_role (RLS'i atlar).
revoke all on public.mevzuat_parcalar from public, anon, authenticated;
grant select on public.mevzuat_parcalar to anon, authenticated;
grant select, insert, update, delete on public.mevzuat_parcalar to service_role;

alter table public.mevzuat_parcalar enable row level security;

drop policy if exists mevzuat_parcalar_select on public.mevzuat_parcalar;
create policy mevzuat_parcalar_select on public.mevzuat_parcalar
  for select to anon, authenticated using (true);

-- Hibrit arama: iki sıralama Reciprocal Rank Fusion ile birleşir: skor = Σ ağırlık / (60 + sıra).
-- Vektör tarafında bir maddenin yalnız en yakın parçası sayılır; sonuç madde başına tek satırdır.
-- 40 aday = hnsw.ef_search varsayılanı (indeks taraması daha fazlasını döndürmez).
-- Mülga maddeler iki tarafta da elenir. security invoker: çağıranın RLS kuralları geçerli.
create or replace function public.mevzuat_ara_hibrit(
  q text,
  q_embedding vector(1024),
  match_count integer default 5,
  metin_agirlik double precision default 1,
  vektor_agirlik double precision default 1
)
returns table (
  id bigint, kanun_no text, kanun_adi text, madde_no text,
  madde_basligi text, metin text, skor double precision
)
language sql stable security invoker
set search_path = public, extensions, pg_catalog
as $$
  with
  metin_sira as (
    select a.id, row_number() over (order by a.skor desc, a.id) as sira
    from public.mevzuat_ara_metin(q, 40) a
  ),
  yakin as materialized (
    select p.madde_id, p.embedding <=> q_embedding as uzaklik
    from public.mevzuat_parcalar p
    order by p.embedding <=> q_embedding
    limit 40
  ),
  vektor_sira as (
    select y.madde_id as id, row_number() over (order by min(y.uzaklik), y.madde_id) as sira
    from yakin y
    join public.mevzuat_maddeleri m on m.id = y.madde_id and not m.mulga
    group by y.madde_id
  ),
  birlesik as (
    select u.id, sum(u.puan) as skor
    from (
      select ms.id, metin_agirlik / (60 + ms.sira) as puan from metin_sira ms
      union all
      select vs.id, vektor_agirlik / (60 + vs.sira) from vektor_sira vs
    ) u
    group by u.id
  )
  select m.id, m.kanun_no, m.kanun_adi, m.madde_no, m.madde_basligi, m.metin, b.skor
  from birlesik b
  join public.mevzuat_maddeleri m on m.id = b.id
  order by b.skor desc, m.kanun_no, m.sira
  limit least(greatest(coalesce(match_count, 5), 1), 50);
$$;

revoke all on function public.mevzuat_ara_hibrit(text, vector, integer, double precision, double precision) from public;
grant execute on function public.mevzuat_ara_hibrit(text, vector, integer, double precision, double precision)
  to anon, authenticated, service_role;

commit;
