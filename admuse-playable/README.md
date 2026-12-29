<p align="center"><a href="../README.md">Overview</a> &nbsp; · &nbsp; <a href="../admuse-video/README.md">Video</a> &nbsp; · &nbsp; <a href="../admuse-image/README.md">Image</a> &nbsp; · &nbsp; <strong>Playable</strong> &nbsp; · &nbsp; <a href="README.zh.md">简体中文</a></p>

<h1 align="center">AdMuse Playable</h1>

<p align="center">Tap to clear three cherries. Pull back to score a goal.</p>

<p align="center">
  <a href="https://arxiv.org/abs/2612.42888"><img height="20" alt="arXiv:2612.42888" src="https://img.shields.io/badge/arXiv-2612.42888-B31B1B?style=flat-square&amp;logo=arxiv&amp;logoColor=white"></a>
</p>

<p align="center"><a href="#from-scratch">From scratch</a> · <a href="#playable-to-playable">Playable to playable</a> · <a href="#interactive-products">Interactive products</a> · <a href="#quickstart">Quickstart</a> · <a href="#offline-checks">Offline checks</a> · <a href="https://arxiv.org/pdf/2612.42888">Technical report (PDF)</a></p>

<p align="center"><a href="../assets/playable/index.html"><img src="../assets/playable/cover.webp" width="853" alt="Miaomiao with Snack hunt, Alpine triples, Neon strike and Flick football"></a></p>

**Play first.** Download the repository and open the [gallery](../assets/playable/index.html) in your browser. Tap a preview to play, restart or save the standalone HTML. No dependencies or API keys.

Some Git hosts display the HTML as source. Alternatively run `python3 admuse-playable/examples/serve_gallery.py` from the repository root and open the [local gallery](http://127.0.0.1:18796/?lang=en).

[Open Image and Playable Studio](../studio/image-playable/README.md) · [Skill entry point](SKILL.md) · [Interaction components](skills/interactive-creative-ad/references/components_guide.md)

## Four inputs, four playable results

<table width="100%">
<tr>
<td width="25%" align="center" valign="top">
  <strong>Text</strong><br>Top-down football. First to three wins.<br><br><a href="../assets/playable/games/kick.html"><img src="../assets/playable/previews/kick.webp" width="164" alt="First to three"></a><br><a href="../assets/playable/games/kick.html">▶ First to three</a>
</td>
<td width="25%" align="center" valign="top">
  <strong>Video</strong><br><a href="../assets/playable/inputs/lantern.mp4">Video input</a><br><br><a href="../assets/playable/games/lantern.html"><img src="../assets/playable/previews/lantern.webp" width="164" alt="Lantern pairs"></a><br><a href="../assets/playable/games/lantern.html">▶ Lantern pairs</a>
</td>
<td width="25%" align="center" valign="top">
  <strong>URL</strong><br><a href="https://play.google.com/store/apps/details?id=com.gamovation.tileclub">Store listing</a><br><br><a href="../assets/playable/games/alpine-triples.html"><img src="../assets/playable/previews/alpine-triples.webp" width="164" alt="Alpine triples"></a><br><a href="../assets/playable/games/alpine-triples.html">▶ Alpine triples</a>
</td>
<td width="25%" align="center" valign="top">
  <strong>Existing HTML</strong><br><a href="../assets/playable/games/abyss-original.html">▶ Play original</a><br><br><a href="../assets/playable/games/abyss.html"><img src="../assets/playable/previews/abyss.webp" width="164" alt="Deep sea maze"></a><br><a href="../assets/playable/games/abyss.html">▶ Deep sea maze</a>
</td>
</tr>
</table>

## From scratch

Start without an existing playable. Lantern pairs checks the values you pick; Header duel turns the ball’s path into a timing decision. Text briefs are condensed. In the video pairs, the clip is on the left and the playable is on the right.

### Text briefs

<table width="100%">
<tr>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/kick.html"><img src="../assets/playable/previews/kick.webp" width="202" alt="First to three"></a><br>
  <strong><a href="../assets/playable/games/kick.html">▶ First to three</a></strong><br>
  Pull a disc back to shoot. Score three goals.
</td>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/water.html"><img src="../assets/playable/previews/water.webp" width="202" alt="Water sort"></a><br>
  <strong><a href="../assets/playable/games/water.html">▶ Water sort</a></strong><br>
  Pour into an empty tube or onto the same color.
</td>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/candy.html"><img src="../assets/playable/previews/candy.webp" width="202" alt="Candy blocks"></a><br>
  <strong><a href="../assets/playable/games/candy.html">▶ Candy blocks</a></strong><br>
  Drag candy into a gap to clear the row.
</td>
</tr>
</table>

<table width="100%">
<tr>
<td width="25%" align="center" valign="top">
  <a href="../assets/playable/games/beach.html"><img src="../assets/playable/previews/beach.webp" width="202" alt="Spot the difference"></a><br>
  <strong><a href="../assets/playable/games/beach.html">▶ Spot the difference</a></strong><br>
  Mark five differences in the lower beach scene.
</td>
<td width="25%" align="center" valign="top">
  <a href="../assets/playable/games/numbers.html"><img src="../assets/playable/previews/numbers.webp" width="202" alt="Pairs and tens"></a><br>
  <strong><a href="../assets/playable/games/numbers.html">▶ Pairs and tens</a></strong><br>
  Tap neighbors that match or add up to ten.
</td>
<td width="25%" align="center" valign="top">
  <a href="../assets/playable/games/burgers.html"><img src="../assets/playable/previews/burgers.webp" width="202" alt="Burger rush"></a><br>
  <strong><a href="../assets/playable/games/burgers.html">▶ Burger rush</a></strong><br>
  Tap the grill, then serve the waiting customer.
</td>
<td width="25%" align="center" valign="top">
  <a href="../assets/playable/games/gems.html"><img src="../assets/playable/gems.webp" width="202" alt="Gem Tide"></a><br>
  <strong><a href="../assets/playable/games/gems.html">▶ Gem Tide</a></strong><br>
  Clear three clusters. Let the columns refill.
</td>
</tr>
</table>

### Gameplay video · clips included

<table width="100%">
<tr>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/inputs/lantern.mp4"><img src="../assets/playable/inputs/lantern.webp" width="176" alt="Lantern pairs"></a><br><a href="../assets/playable/inputs/lantern.mp4">Video input</a>
</td>
<td width="33%" align="center" valign="top">
  <strong><a href="../assets/playable/games/lantern.html">▶ Lantern pairs</a></strong><br><br>Match lanterns by value or by a sum of ten.
</td>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/lantern.html"><img src="../assets/playable/previews/lantern.webp" width="176" alt="Lantern pairs"></a><br><a href="../assets/playable/games/lantern.html">▶ Play HTML</a>
</td>
</tr>
<tr>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/inputs/duel.mp4"><img src="../assets/playable/inputs/duel.webp" width="176" alt="Header duel"></a><br><a href="../assets/playable/inputs/duel.mp4">Video input</a>
</td>
<td width="33%" align="center" valign="top">
  <strong><a href="../assets/playable/games/duel.html">▶ Header duel</a></strong><br><br>Time a jump and head the ball past your rival.
</td>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/duel.html"><img src="../assets/playable/previews/duel.webp" width="176" alt="Header duel"></a><br><a href="../assets/playable/games/duel.html">▶ Play HTML</a>
</td>
</tr>
</table>

### More video briefs · outputs only

<table width="100%">
<tr>
<td width="25%" align="center" valign="top">
  <a href="../assets/playable/games/tile-tower.html"><img src="../assets/playable/previews/tile-tower.webp" width="202" alt="Tile tower"></a><br>
  <strong><a href="../assets/playable/games/tile-tower.html">▶ Tile tower</a></strong><br>
  Swipe to turn the tower. Tap three matching tiles.
</td>
<td width="25%" align="center" valign="top">
  <a href="../assets/playable/games/feed-the-pup.html"><img src="../assets/playable/previews/feed-the-pup.webp" width="202" alt="Feed the pup"></a><br>
  <strong><a href="../assets/playable/games/feed-the-pup.html">▶ Feed the pup</a></strong><br>
  Pick three bananas to feed the pup.
</td>
<td width="25%" align="center" valign="top">
  <a href="../assets/playable/games/arena-hop.html"><img src="../assets/playable/previews/arena-hop.webp" width="202" alt="Arena hop"></a><br>
  <strong><a href="../assets/playable/games/arena-hop.html">▶ Arena hop</a></strong><br>
  Pull back to shoot. Score to switch pitches.
</td>
<td width="25%" align="center" valign="top">
  <a href="../assets/playable/games/neon-fruit.html"><img src="../assets/playable/previews/neon-fruit.webp" width="202" alt="Neon fruit"></a><br>
  <strong><a href="../assets/playable/games/neon-fruit.html">▶ Neon fruit</a></strong><br>
  Connect fruit and watch the attempt counter.
</td>
</tr>
</table>

### Store URL

<table width="100%">
<tr>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/alpine-triples.html"><img src="../assets/playable/previews/alpine-triples.webp" width="202" alt="Alpine triples"></a><br>
  <strong><a href="../assets/playable/games/alpine-triples.html">▶ Alpine triples</a></strong><br>
  Free up tray space by matching three exposed tiles.<br>
  <a href="https://play.google.com/store/apps/details?id=com.gamovation.tileclub">Store listing</a>
</td>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/ice.html"><img src="../assets/playable/previews/ice.webp" width="202" alt="Break the ice"></a><br>
  <strong><a href="../assets/playable/games/ice.html">▶ Break the ice</a></strong><br>
  Based on the listing and brief: swipe across the ice.<br>
  <a href="https://play.google.com/store/apps/details?id=com.brain.logic.joygame">Store listing</a>
</td>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/striker.html"><img src="../assets/playable/previews/striker.webp" width="202" alt="Three-star striker"></a><br>
  <strong><a href="../assets/playable/games/striker.html">▶ Three-star striker</a></strong><br>
  Aim the blue disc past the red defenders.<br>
  <a href="https://play.google.com/store/apps/details?id=com.miniclip.soccerstars&amp;hl=en">Store listing</a>
</td>
</tr>
</table>

## Playable to playable

Start with a working HTML. In the maze, tap an arrow with an unobstructed path, then try the same route in the other build. The two Flux Cup themes share shot physics and differ only in palette.

### Original HTML → revised HTML

<table width="100%">
<tr>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/abyss-original.html"><img src="../assets/playable/previews/abyss-original.webp" width="154" alt="Deep sea maze · Original"></a><br><a href="../assets/playable/games/abyss-original.html">▶ Original</a>
</td>
<td width="33%" align="center" valign="top">
  <strong><a href="../assets/playable/games/abyss.html">Deep sea maze</a></strong><br><br>The same arrow maze, recast as glowing underwater ruins.
</td>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/abyss.html"><img src="../assets/playable/previews/abyss.webp" width="154" alt="Deep sea maze · Remix"></a><br><a href="../assets/playable/games/abyss.html">▶ Remix</a>
</td>
</tr>
<tr>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/neon-original.html"><img src="../assets/playable/previews/neon-original.webp" width="154" alt="Neon strike · Original"></a><br><a href="../assets/playable/games/neon-original.html">▶ Original</a>
</td>
<td width="33%" align="center" valign="top">
  <strong><a href="../assets/playable/games/neon-strike.html">Neon strike</a></strong><br><br>Compare the goalposts while keeping the jump controls.
</td>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/neon-strike.html"><img src="../assets/playable/previews/neon-strike.webp" width="154" alt="Neon strike · Remix"></a><br><a href="../assets/playable/games/neon-strike.html">▶ Remix</a>
</td>
</tr>
<tr>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/tower-original.html"><img src="../assets/playable/previews/tower-original.webp" width="154" alt="Tile tower · Original"></a><br><a href="../assets/playable/games/tower-original.html">▶ Original</a>
</td>
<td width="33%" align="center" valign="top">
  <strong><a href="../assets/playable/games/tile-tower.html">Tile tower</a></strong><br><br>Compare the opening cue and the tiles as you turn.
</td>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/tile-tower.html"><img src="../assets/playable/previews/tile-tower.webp" width="154" alt="Tile tower · Remix"></a><br><a href="../assets/playable/games/tile-tower.html">▶ Remix</a>
</td>
</tr>
<tr>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/alpine-original.html"><img src="../assets/playable/previews/alpine-original.webp" width="154" alt="Alpine triples · Original"></a><br><a href="../assets/playable/games/alpine-original.html">▶ Original</a>
</td>
<td width="33%" align="center" valign="top">
  <strong><a href="../assets/playable/games/alpine-triples.html">Alpine triples</a></strong><br><br>Compare tile sizes and spacing with the same tray rule.
</td>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/alpine-triples.html"><img src="../assets/playable/previews/alpine-triples.webp" width="154" alt="Alpine triples · Remix"></a><br><a href="../assets/playable/games/alpine-triples.html">▶ Remix</a>
</td>
</tr>
<tr>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/flux.html"><img src="../assets/playable/flux.webp" width="154" alt="Flux Cup at sunset · Original"></a><br><a href="../assets/playable/games/flux.html">▶ Original</a>
</td>
<td width="33%" align="center" valign="top">
  <strong><a href="../assets/playable/games/flux-sunset.html">Flux Cup at sunset</a></strong><br><br>Change the palette without changing the shot physics.
</td>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/flux-sunset.html"><img src="../assets/playable/flux-sunset.webp" width="154" alt="Flux Cup at sunset · Remix"></a><br><a href="../assets/playable/games/flux-sunset.html">▶ Remix</a>
</td>
</tr>
</table>

### More variations

These variations are shown without an attributed parent build.

<table width="100%">
<tr>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/snack-hunt.html"><img src="../assets/playable/previews/snack-hunt.webp" width="202" alt="Snack hunt"></a><br>
  <strong><a href="../assets/playable/games/snack-hunt.html">▶ Snack hunt</a></strong><br>
  Find matching snack packs to fill the slots.
</td>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/flick-football.html"><img src="../assets/playable/previews/flick-football.webp" width="202" alt="Flick football"></a><br>
  <strong><a href="../assets/playable/games/flick-football.html">▶ Flick football</a></strong><br>
  Pull back the bottom disc and release.
</td>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/snow-village.html"><img src="../assets/playable/previews/snow-village.webp" width="202" alt="Snow village"></a><br>
  <strong><a href="../assets/playable/games/snow-village.html">▶ Snow village</a></strong><br>
  Tap the snowy pitch after the countdown.
</td>
</tr>
<tr>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/carrom.html"><img src="../assets/playable/previews/carrom.webp" width="202" alt="Carrom"></a><br>
  <strong><a href="../assets/playable/games/carrom.html">▶ Carrom</a></strong><br>
  Position the striker with the slider, then pull it back.
</td>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/arctic-kick.html"><img src="../assets/playable/previews/arctic-kick.webp" width="202" alt="Arctic kick"></a><br>
  <strong><a href="../assets/playable/games/arctic-kick.html">▶ Arctic kick</a></strong><br>
  Jump to intercept the ball on ice.
</td>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/savanna-kick.html"><img src="../assets/playable/previews/savanna-kick.webp" width="202" alt="Savanna kick"></a><br>
  <strong><a href="../assets/playable/games/savanna-kick.html">▶ Savanna kick</a></strong><br>
  Move and jump against a sunset skyline.
</td>
</tr>
</table>

## Interactive products

Make the product the object of play. Spin to reveal a coffee, aim for a plush color, or change the order of the layers in a drink. The first two examples use AdMuse Image photography. The third uses copy and vector art.

### Product photo or copy → playable ad

<table width="100%">
<tr>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/coffee.html"><img src="../assets/playable/previews/coffee.webp" width="202" alt="Coffee wheel"></a><br>
  <strong><a href="../assets/playable/games/coffee.html">▶ Coffee wheel</a></strong><br>
  Spin the wheel to discover a coffee blend.<br>
  <a href="../assets/playable/inputs/coffee.webp">Product photo</a>
</td>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/claw.html"><img src="../assets/playable/previews/claw.webp" width="202" alt="Mushroom claw"></a><br>
  <strong><a href="../assets/playable/games/claw.html">▶ Mushroom claw</a></strong><br>
  Line up the claw and grab a plush mushroom.<br>
  <a href="../assets/playable/inputs/forest.webp">Product photo</a>
</td>
<td width="33%" align="center" valign="top">
  <a href="../assets/playable/games/zest.html"><img src="../assets/playable/zest.webp" width="202" alt="Sunburst"></a><br>
  <strong><a href="../assets/playable/games/zest.html">▶ Sunburst</a></strong><br>
  Pick three citrus slices to layer the drink.
</td>
</tr>
</table>

Example sources: [Coffee wheel](examples/coffee/wheel.html) · [Mushroom claw](examples/claw/game.html) · [Sunburst](examples/zest.js).

30 cards link to 33 distinct HTML files, including five originals. Alpine triples and Tile tower each appear in two groups. See [asset notes](../assets/playable/README.md) for project builds versus authored examples.

## Quickstart

**Play a round.** Run these commands from the repository root with Python 3.10 or later. The examples need no model API key.

```sh
python3 -m pip install -r admuse-playable/requirements.txt
python3 admuse-playable/examples/build.py
```

Open `workspace/playable/flux.html` in a browser. Press the ball, pull down and slightly left, then release when the dots line up with the right target. Score twice and tap **Play again**. The same folder contains `flux-sunset.html`, `gems.html` and `zest.html`.

**Make your own.** Install the skill and check the environment from the repository root:

```sh
npx skills add ./admuse-playable --skill admuse-playable
python3 admuse-playable/skills/interactive-creative-ad/scripts/agent_toolkit.py doctor
```

Attach a drink photo you have permission to use and try this prompt in your agent:

> Make a portrait playable. Keep the shape and logo of the can. Let me tap three citrus slices in any order. Add a layer of juice with each tap, but don't count a slice twice. Reveal the finished drink and let me replay. Deliver one offline HTML file.

The toolkit can cut out a product from a photo. For new sprites or backgrounds, use the agent's built-in image tools or [configure a provider](docs/providers.md). [Setup and dependencies](docs/setup.md)

With Python 3.10+ and Pillow, rebuild the two product examples separately:

```sh
python3 admuse-playable/examples/coffee/build.py
python3 admuse-playable/examples/claw/build.py
```

## Offline checks

After building the examples, optionally install Playwright to exercise all four files with mouse and touch input in offline Chromium:

```sh
python3 -m pip install playwright
python3 -m playwright install chromium
python3 admuse-playable/examples/check.py
```

The script checks that misses, saves, lone gems and repeated ingredients earn no points. It also checks for a win, a working replay button, page errors and HTTP(S) requests.

[Build settings](examples/build.py) · [Shared stage](examples/stage.js) · [Playthrough checks](examples/check.py) · [Media sources and scope](../assets/playable/README.md)
