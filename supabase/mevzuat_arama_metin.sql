-- JurisPath: mevzuat_maddeleri üzerinde Türkçe tam metin arama (1. adım, embedding'siz).
-- Önce supabase/mevzuat_maddeleri.sql çalışmış olmalı. Tekrar çalıştırmak güvenlidir.
-- Vektör kısmı embedding modeli seçildikten sonra ayrı dosyada eklenecek.

begin;

-- Aranabilir metin: madde başlığı (A, en ağır), madde metni (B), kanun adı (C).
-- 'turkish' Postgres'in yerleşik Snowball kök bulucusudur (5 harf kırpma yerine).
alter table public.mevzuat_maddeleri
  add column if not exists arama_tsv tsvector generated always as (
    setweight(to_tsvector('turkish'::regconfig, coalesce(madde_basligi, '')), 'A') ||
    setweight(to_tsvector('turkish'::regconfig, metin), 'B') ||
    setweight(to_tsvector('turkish'::regconfig, kanun_adi), 'C')
  ) stored;

create index if not exists mevzuat_maddeleri_arama_tsv_idx
  on public.mevzuat_maddeleri using gin (arama_tsv);

-- Doğal dil sorusu için: kelimeler VEYA ile aranır; skor, eşleşen her kökün seyrekliği (IDF)
-- toplamıdır, başlıkta geçen kök iki kat sayılır. Mülga maddeler hiç dönmez.
-- security invoker: çağıranın RLS kuralları geçerli (anon/authenticated mülga görmez).
create or replace function public.mevzuat_ara_metin(q text, match_count integer default 5)
returns table (
  id bigint, kanun_no text, kanun_adi text, madde_no text,
  madde_basligi text, metin text, skor double precision
)
language sql stable security invoker
set search_path = public, pg_catalog
as $$
  with
  kok as (
    select distinct l as kelime
    from unnest(tsvector_to_array(to_tsvector('turkish'::regconfig, coalesce(q, '')))) as l
    where length(l) >= 2
  ),
  toplam as (
    select greatest(count(*), 1)::double precision as n
    from public.mevzuat_maddeleri where not mulga
  ),
  agirlik as (
    select quote_literal(k.kelime)::tsquery as tq, ln(t.n / df.c) as idf
    from kok k
    cross join toplam t
    cross join lateral (
      select count(*)::double precision as c
      from public.mevzuat_maddeleri m
      where not m.mulga and m.arama_tsv @@ quote_literal(k.kelime)::tsquery
    ) df
    where df.c > 0
  ),
  skor as (
    select m.id,
           sum(a.idf * case when ts_filter(m.arama_tsv, '{a}') @@ a.tq then 2 else 1 end) as s
    from public.mevzuat_maddeleri m
    join agirlik a on m.arama_tsv @@ a.tq
    where not m.mulga
    group by m.id
  )
  select m.id, m.kanun_no, m.kanun_adi, m.madde_no, m.madde_basligi, m.metin, s.s
  from skor s
  join public.mevzuat_maddeleri m on m.id = s.id
  order by s.s desc, m.kanun_no, m.sira
  limit least(greatest(coalesce(match_count, 5), 1), 50);
$$;

revoke all on function public.mevzuat_ara_metin(text, integer) from public;
grant execute on function public.mevzuat_ara_metin(text, integer) to anon, authenticated, service_role;

commit;
