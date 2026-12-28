<p align="center"><a href="../README.md">Overview</a> &nbsp; · &nbsp; <a href="../admuse-video/README.md">Video</a> &nbsp; · &nbsp; <strong>Image</strong> &nbsp; · &nbsp; <a href="../admuse-playable/README.md">Playable</a> &nbsp; · &nbsp; <a href="README.zh.md">简体中文</a></p>

<h1 align="center">AdMuse Image</h1>

<p align="center">One product. Nine images. One story.</p>

<p align="center">
  <strong><a href="#quickstart">Quickstart</a> · <a href="#demo-gallery">12 ad sets</a> · <a href="#skill-comparisons">5 comparisons</a> · <a href="#stepo">StePO</a> · <a href="#model-cards">Model cards</a> · <a href="https://huggingface.co/spaces/ZhangxinruBIT/AdMuse-Image">Hugging Face</a></strong>
</p>

<p align="center">
  <a href="../assets/image/admuse-image.png"><img src="../assets/image/previews/admuse-image.webp" width="853" alt="Cat food and a penguin charm shown in two nine-panel ads"></a>
</p>

A family feeding its cat and a close-up view of a plush charm call for different shots. AdMuse Image plans each set around the product, from the first wide shot to the last detail.

[Watch the red pot demo](https://github.com/user-attachments/assets/1aa0845a-8b9c-49b5-9ac5-678a88624601) · [Open the image and playable studio](../studio/image-playable/README.md) · [Read the agent skill](SKILL.md)

## Quickstart

Run this from the root of your local checkout. The [setup guide](docs/first-start.md) covers Python, Pillow and the bundled utilities.

```sh
npx skills add ./admuse-image --skill admuse-image
python3 -m pip install -r admuse-image/requirements.txt
```

Attach a reference photo and ask your agent to make an ad.

> Make a nine-panel ad for this tea set. Place the full set in the center. Show the glaze, the rim and the pour in close-up, then use the other panels to tell the story of an afternoon with friends.

The agent can use its own image tools or an [optional provider](docs/providers.md). Keep the plan and references to revise individual panels.

## Choose a skill

| Task | Skill |
| --- | --- |
| Recreate the layout of a reference grid with your own product | [Nine-panel ad](skills/nine-grid-ad-replica/SKILL.md) |
| Swap a product or explore four different layouts | [Single ad](skills/ad-image-replica/SKILL.md) |
| Plan a product detail page or a set of listing images | [E-commerce set](skills/ad-ecommerce-set/SKILL.md) |
| Extend a composition to fit other aspect ratios | [Multi-ratio](skills/ad-multi-ratio/SKILL.md) |
| Adapt one product story for several audiences | [Persona grids](skills/persona-nine/SKILL.md) |

## Demo gallery

### Featured ads

Select any grid to see all nine panels at full size.

<table>
<tr>
<td align="center" valign="top" width="33%">
  <a href="../assets/image/lip.jpg"><img src="../assets/image/previews/lip.webp" width="250" alt="Velvet lip tint. A swatch, a close-up and the full look."></a><br>
  <strong><a href="../assets/image/lip.jpg">Velvet lip tint</a></strong><br>
  A swatch, a close-up and the full look
</td>
<td align="center" valign="top" width="33%">
  <a href="../assets/image/power.jpg"><img src="../assets/image/previews/power.webp" width="250" alt="Car charger. Ports, cable and in-car setup."></a><br>
  <strong><a href="../assets/image/power.jpg">Car charger</a></strong><br>
  Ports, cable and in-car setup
</td>
<td align="center" valign="top" width="33%">
  <a href="../assets/image/loquat.jpg"><img src="../assets/image/previews/loquat.webp" width="250" alt="Loquat tea. Fresh fruit, ice and a summer picnic."></a><br>
  <strong><a href="../assets/image/loquat.jpg">Loquat tea</a></strong><br>
  Fresh fruit, ice and a summer picnic
</td>
</tr>
<tr>
<td align="center" valign="top" width="33%">
  <a href="../assets/image/tea.jpg"><img src="../assets/image/previews/tea.webp" width="250" alt="Blue and white porcelain. One moon frames nine views."></a><br>
  <strong><a href="../assets/image/tea.jpg">Blue and white porcelain</a></strong><br>
  One moon frames nine views
</td>
<td align="center" valign="top" width="33%">
  <a href="../assets/image/forest.jpg"><img src="../assets/image/previews/forest.webp" width="250" alt="Mushroom toys. A whole collection in one meadow."></a><br>
  <strong><a href="../assets/image/forest.jpg">Mushroom toys</a></strong><br>
  A whole collection in one meadow
</td>
<td align="center" valign="top" width="33%">
  <a href="../assets/image/gift.jpg"><img src="../assets/image/previews/gift.webp" width="250" alt="Beauty gift set. Lipsticks and a gift box in deep red."></a><br>
  <strong><a href="../assets/image/gift.jpg">Beauty gift set</a></strong><br>
  Lipsticks and a gift box in deep red
</td>
</tr>
</table>

#### More products and styles

<table>
<tr>
<td align="center" valign="top" width="33%">
  <a href="../assets/image/apple.jpg"><img src="../assets/image/previews/apple.webp" width="250" alt="Green apple juice. From orchard to bottle."></a><br>
  <strong><a href="../assets/image/apple.jpg">Green apple juice</a></strong><br>
  From orchard to bottle
</td>
<td align="center" valign="top" width="33%">
  <a href="../assets/image/coffee.jpg"><img src="../assets/image/previews/coffee.webp" width="250" alt="Coffee selection. Three blends and their serving styles."></a><br>
  <strong><a href="../assets/image/coffee.jpg">Coffee selection</a></strong><br>
  Three blends and their serving styles
</td>
<td align="center" valign="top" width="33%">
  <a href="../assets/image/home.jpg"><img src="../assets/image/previews/home.webp" width="250" alt="Warm interiors. A room-by-room tour."></a><br>
  <strong><a href="../assets/image/home.jpg">Warm interiors</a></strong><br>
  A room-by-room tour
</td>
</tr>
<tr>
<td align="center" valign="top" width="33%">
  <a href="../assets/image/sock.jpg"><img src="../assets/image/previews/sock.webp" width="250" alt="Colorful socks. Patterns, texture and fit."></a><br>
  <strong><a href="../assets/image/sock.jpg">Colorful socks</a></strong><br>
  Patterns, texture and fit
</td>
<td align="center" valign="top" width="33%">
  <a href="../assets/image/color.jpg"><img src="../assets/image/previews/color.webp" width="250" alt="Art markers. From the box to the color chart."></a><br>
  <strong><a href="../assets/image/color.jpg">Art markers</a></strong><br>
  From the box to the color chart
</td>
<td align="center" valign="top" width="33%">
  <a href="../assets/image/bead.jpg"><img src="../assets/image/previews/bead.webp" width="250" alt="Bead craft kit. From loose beads to finished charms."></a><br>
  <strong><a href="../assets/image/bead.jpg">Bead craft kit</a></strong><br>
  From loose beads to finished charms
</td>
</tr>
</table>

## Skill comparisons

The five examples below show how a production skill changes the result for the same brief. The reference ads are illustrative. The labels identify the production workflows used in these examples. See [Choose a skill](#choose-a-skill) for the installable workflows in this checkout.

#### Lip tint · nine panels · `nine-grid-ad-prompt`

<p align="center">
  <a href="../assets/image/skill-compare-lip-tint.jpg"><img src="../assets/image/previews/skill-compare-lip-tint.webp" width="100%" alt="Lip tint. Reference, product photos, the grid without the skill and the grid with the skill."></a>
</p>

- **With skill** — Keeps the reference's layout, where panels repeat in mirrored positions. The tube matches the product photos: brown marbled cap and vertical PERFECT DIARY wordmark. The model is the one from the product photos.
- **Without skill** — Nine unrelated panels that ignore the reference layout. The cap is redrawn in cream with a deer logo, so the tube no longer looks like the real product. The model is replaced with a stranger.

#### Online piano course · nine panels · `nine-grid-ad-prompt`

<p align="center">
  <a href="../assets/image/skill-compare-piano-course.jpg"><img src="../assets/image/previews/skill-compare-piano-course.webp" width="100%" alt="Piano course. Reference, product photos, two grids without the skill and the grid with the skill."></a>
</p>

- **With skill** — Reads as an online-course ad, like the reference. It has an orange course header, a checklist of selling points, "add the teacher to claim your class" steps and a 2 × 2 audience panel in the center. The instructor is the one in the product photos.
- **Without skill (two tries)** — Both look like lifestyle posters, not course ads. The first replaces the instructor with stock models. The second keeps her, but a character in the subtitle renders as an empty box.

#### Movie studio game · nine panels · `nine-grid-ad-prompt`

<p align="center">
  <a href="../assets/image/skill-compare-movie-studio.jpg"><img src="../assets/image/previews/skill-compare-movie-studio.webp" width="100%" alt="Movie studio game. Reference, gameplay frames, the grid without the skill and the grid with the skill."></a>
</p>

- **With skill** — Follows the reference's split. The top six panels form one continuous scene with the character raising a glass. The bottom three are gameplay panels with level and income counters.
- **Without skill** — Nine separate cartoon panels. It invents a costumed superhero and an award statuette that appear nowhere in the game footage, which also creates third-party IP risk.

#### Personal loan · single image 9:16 · `single-ad-prompt`

<p align="center">
  <a href="../assets/image/skill-compare-loan-chat.jpg"><img src="../assets/image/previews/skill-compare-loan-chat.webp" width="100%" alt="Personal loan. Reference, product photos, the image without the skill and the image with the skill."></a>
</p>

- **With skill** — Copies the reference's chat-screenshot format, so the ad blends into a social feed. The selling points become a conversation, the example amount becomes a transfer card, and the compliance text sits at the bottom.
- **Without skill** — A generic blue finance banner. The text is there, but the ad looks like every other loan ad and loses the native feel of the reference.

#### Romance game · single image 9:16 · `single-ad-prompt`

<p align="center">
  <a href="../assets/image/skill-compare-romance-game.jpg"><img src="../assets/image/previews/skill-compare-romance-game.webp" width="100%" alt="Romance game. Reference, key art, the image without the skill and the image with the skill."></a>
</p>

- **With skill** — Keeps the key art from the second product photo: the feathered headpiece, the silver-haired man carrying her, and the chains and costume details.
- **Without skill** — Redraws the couple in a different pose and outfits, and drops the feathered headpiece. The first character of the title is malformed.

## StePO

[StePO](stepo/README.md) improves a planner’s instructions across a whole task. It repeats each evaluation, measures which edits helped and compresses the prompt while preserving useful rules. You can try the offline example with a mock slogan generator. No API key is required.

Run these commands from the repository root in a separate Python environment.

```bash
cd admuse-image/stepo
python3 -m pip install -e .
cd examples/01_quickstart_mock
APO_LLM_BACKEND=mock bash scripts/run_quickstart.sh
```

The example resets its own run state each time. See the [architecture](stepo/docs/ARCHITECTURE.md), [configuration guide](stepo/docs/CONFIGURATION.md) and [MIT license](stepo/LICENSE).

## Model cards

In the research workflow, **Plan** assigns a purpose, a reference and a drawing instruction to each panel. A renderer creates the images. **Critic** compares each panel with the product photos. **Reward** ranks the approved sets by predicted click appeal, guiding the agent toward more engaging ads. A preference score alone cannot establish a live click-through rate lift.

| Model | What to look for | Example output |
| --- | --- | --- |
| **Plan** | Which photo supports each shot? | Nine instructions linked to reference photos |
| **Critic** | Does the product match its references? | An overall verdict, panel numbers and evidence |
| **Reward** | Which approved layout is more likely to attract a click? | A relative ranking for comparable ads |

[Explore all three bilingual model cards on Hugging Face](https://huggingface.co/spaces/ZhangxinruBIT/AdMuse-Image). The walkthrough uses a fictional speaker and illustrative scores. This checkout contains the agent skills and local studio. Model weights and training data are excluded.

[Image asset notes](../assets/image/README.md) · [License](LICENSE) · [Notice](NOTICE)
