/* Piyasa Radarı — istemci ayarları.
   Depo adı/hesap değişirse burayı güncelle. */
window.RADAR_CONFIG = {
  owner: "Glish0s",
  repo: "PiyasaRadari",
  branches: ["main", "master"],
  refreshSeconds: 20,
  defaultSymbol: "OANDA:XAUUSD",
  /* Anlık Analiz → grafik fotoğrafı yorumu (anahtar cihazda saklanır; panele yazılmaz).
     Gemini ücretsiz anahtar: https://aistudio.google.com/apikey (kart gerekmez, günlük kota var).
     OpenAI seçilirse hesabındaki kredi kullanılır. Model adlarını buradan değiştirebilirsin. */
  aiVision: {
    provider: "gemini",
    geminiModel: "gemini-2.5-flash",
    openaiModel: "gpt-4o-mini",
    openaiBaseUrl: "https://api.openai.com/v1"
  }
};
