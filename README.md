# Алтны агент (cTrader demo)

Хүчин зүйлсийг харьцуулж, таамаглаж, **зөвхөн demo дансан дээр** өөрөө арилжаалж, үр дүнгээсээ сурна.
Live серверийн хаяг кодод байхгүй.

## Суулгах (Linux VPS, /opt/gold-agent)
```
docker compose run --rm agent python main.py setup    # түлхүүрүүдийг асууж, шалгана
docker compose run --rm agent python main.py doctor   # бүх холболтыг шалгана
docker compose up -d                                  # асаана
docker compose exec agent python history.py           # түүхийн судалгаа (нэг удаа)
```
Хэрэгтэй: шинэ Telegram бот, FRED түлхүүр, cTrader Open API-ийн Client ID, Secret, Access token, Refresh token (trading эрхтэй).

## Хязгаар (`config.py`)
Арилжаанд 1%, нэг зэрэг 1, өдөрт 3%, нийт 10% алдвал зогсоно. Чухал мэдээнээс ±30 минут орохгүй.
Stop ба зорилт: өдрийн хэлбэлзлийн 1.5 дахин, брокерын серверт байрлана. Дээд тал нь 5 арилжааны өдөр барина.

## Telegram
📊 Тойм · 💼 Арилжаа · ⚙️ Төлөв · 🛑 Зогсоох / ▶️ Үргэлжлүүлэх. Шинэ жинг буцаах: `/butsaah`
Автоматаар: 08:00 тойм, 15:30 ба 22:30 шийдвэр, арилжааны үр дүн, ням 20:00 ахиц, сар бүр сайжруулалтын санал.

## Засвар
| Шинж | Хийх |
|---|---|
| Ажиллахгүй | `docker compose logs --tail 50` |
| Дахин асаах | `docker compose restart` |
| Токен хүчингүй | cTrader-ээс шинэ токен аваад `setup` дахин |
| Бүрэн зогсоох | `docker compose down` (нээлттэй demo арилжааны stop брокер дээр үлдэнэ) |

Өгөгдөл: `data/`. Өдөр бүр нөөцөлж, эвдэрвэл өөрөө сэргээнэ.

Тест: `python tests/test_trading.py`, `test_agent.py`, `test_history.py`
