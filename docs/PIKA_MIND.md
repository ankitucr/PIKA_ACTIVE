# PIKA Mind — model-free brain loop

`lakshya -> yaad karo -> faisla -> code banao (search se) -> aapka approval -> chalao -> natije se seekho`

Koi model ya AI API nahi. Naya tool aapke examples se banta hai: Pika apne
innate operations, approved skills aur seekhe hue repos ke chhote pure
functions ko jodkar (3 step tak) wo chain dhoondhti hai jo examples pass kare.
Blocks me do-input operations (`[a, b]`), `map`, `filter`, `count`, examples se
nikle constants aur ek `if/else` bhi hain. `if/else` ke liye dono taraf kam se
kam 2 examples chahiye, isliye 6 ya zyada examples do.
Har example pass hona zaroori hai.

## Apna neural network (dream)

```powershell
python -m core.mind dream
```

Pika khud random programs banati hai, unhe chalati hai, aur apna chhota neural
network (numpy, CPU) train karti hai jo examples dekh kar andaza lagata hai ki
kaunse blocks lagenge. Saadi search fail ho to ye 4 step tak gehri search ko
disha deta hai. Koi bahari model, dataset ya API nahi.

Cloud test (60 naye 4-step tasks, har task 4s): bina network 28, network ke saath
32 solve. 3-step par 47 vs 49. Fayda asli hai par abhi chhota hai.

## Use

`snake.json`:

```json
[["Hello World", "hello_world"], ["A B C", "a_b_c"], ["Pika Brain", "pika_brain"]]
```

```powershell
python -m core.mind solve snake_case snake.json --description "snake case banao"
python -m core.mind approve <proposal_id>      # code dikhega, id type karni hogi
python -m core.mind use snake_case '\"New Tool\"'   # Windows PowerShell quoting
python -m core.mind feedback snake_case sahi    # ya galat
python -m core.mind status
python -m core.mind solve naam examples.json --learn   # atke to platforms se seekho
python -m core.mind grow --every-hours 6        # unsolved lakshya dobara try karo
python -m core.mind apply <candidate_id>        # /evolve ka verified patch lagao
```

Live session me yahi `/mind ...`. Linux/macOS par input `'"New Tool"'` likhein.

## Roz ka kaam (daily)

```powershell
python -m core.mind daily
```

Ek topic seekhti hai, naya network train karti hai, purane se compare karke behtar
ya barabar ho tabhi rakhti hai, atke lakshya dobara try karti hai aur report
`data/pika_daily.jsonl` me likhti hai. `score` alag fixed tasks par naapa jata
hai. 1-2 ka farak shor ho sakta hai, kyunki search time-limit par chalti hai.

Apne topics `data/pika_topics.txt` me likho, ek line me ek.

Windows par roz 9 baje (project folder me, PowerShell):

```powershell
schtasks /Create /SC DAILY /ST 09:00 /TN PikaDaily /TR "\"$PWD\scripts\pika_daily.cmd\""
schtasks /Run /TN PikaDaily      # abhi test karo
schtasks /Delete /TN PikaDaily   # band karna ho to
```

Us waqt PC on aur aap logged in hone chahiye.

## Library, Planner, anubhav, jigyasa

| Hissa | Kaam | Cloud me naapa |
|---|---|---|
| Planner | dict/list jawab ke har field ko alag solve karke jodta hai | 20 two-field tasks: 0 -> 20 |
| Library | approved skills me do baar aaye step-jode naya block bante hain | 12 milte-julte tasks: 5 -> 12 |
| Anubhav | approved skills network ki training me dobara aati hain | asar naapa nahi |
| Jigyasa | fail hone wale blocks par zyada sapne | 50 tasks: 32 -> 28, isliye band (`PIKA_CURIOSITY=1` se on) |

Planner aur Library ke test tasks unki taakat dikhane ke liye banaye gaye the;
asli kaam par fayda kam ho sakta hai.

## Niyam

- Internet se aaya code sirf Docker sandbox me chalta hai. Docker na ho to Pika
  sirf apne innate operations use karti hai.
- Har naya tool aur har source patch aapki typed approval maangta hai.
- `apply` backup leta hai, tests chalata hai, naya failure aaye to rollback.
  Gates, sandbox, tests aur dotfiles ko ye badal nahi sakta.

## Seema

Ye insaani dimag nahi hai. Loops, naye algorithm ya lambi programs search se
nahi banenge. Examples pass hona har input par sahi hone ki guarantee nahi hai.
