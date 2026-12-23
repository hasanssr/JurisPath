// mevzuat_maddeleri.madde_no: '14', '47/A', '68/a', 'Geçici 1', 'Ek 3', 'Ek Geçici'
// Eski kayıtlarda 'Madde 344' ya da 'Geçici Madde 1' biçimi de gelebilir.
const TURLER = [
  [/^ek\s+ge[çc][iİ]c[iİ](?=\s|$)/i, 'Ek Geçici'],
  [/^ge[çc][iİ]c[iİ](?=\s|$)/i, 'Geçici'],
  [/^ek(?=\s|$)/i, 'Ek'],
  [/^m[üu]kerrer(?=\s|$)/i, 'Mükerrer'],
];

const stripMadde = (s) => s.trim().replace(/^(?:madde(?:\s+|$))+/i, '');

export const formatArticleName = (raw) => {
  const str = stripMadde(String(raw ?? ''));
  if (!str) return '';
  for (const [re, ad] of TURLER) {
    if (re.test(str)) return `${ad} Madde ${stripMadde(str.replace(re, ''))}`.trim();
  }
  return `Madde ${str}`;
};
