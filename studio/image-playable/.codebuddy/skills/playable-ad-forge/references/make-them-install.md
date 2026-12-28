# Making them want to install

A playable converts when it gives a taste and holds back the meal. The viewer should finish the ad
feeling three things:

- "I'm good at this";
- "I'm one step from something big";
- "there's more I haven't seen".

Plan an experience, not a timed sequence: visible progress, pressure or a credible near-miss,
an earned high point, and a reason to continue. Consider all four against the source and user
input, then adapt or combine them. In strict reconstruction preserve the real beats. For a concept
explain intentional additions. No fabricated result, unsupported teaser, or fixed timestamp.

Length and difficulty move conversion, and an ad whose mechanics differ from the game loses players
after install. The levers below are studio practice, not published benchmarks: A/B test them per
game.

## 1. Make the first action legible and rewarding

- Feedback follows the actual input: a selected number, an aiming path, a held charge, or a
  tile reaching its slot. Big bursts and sound are optional, not default responses.
- Never make the first touch wait for an animation or open a menu.

## 2. Make the viewer feel strong fast

- Let players see progress in the game's own language: a clearer board, a better shot, a tray
  resolved under pressure, or actual power growth. Use a counter only when it clarifies progress.

## 3. Give one real choice

- One decision that changes what happens: a card, a gate, a tower spot, which shooter goes next.
- A choice turns "an ad" into "my run", and the end card can name it: "Your Drone Ring build".

## 4. Show more than you give (the tease)

- **Find the tease in the recording.** In analysis, list what the recording shows that the ad
  doesn't let the player reach: a bigger boss, a new area, the next tier, a second weapon, a
  level-select map. Example: a recording shows a boss that the ad never reaches. From an idea, tease
  only what the brief names. If it names none, end without a tease and say so in `notes.md`.
- **Put a glimpse of it in the ad:**
  - a locked silhouette with a "?";
  - a "NEXT:" banner as the result fades;
  - the map scrolling past one more locked island;
  - the chain's last tier shown as a shadow.
- **Only tease what the real game has.** A tease the game can't keep is the expectation mismatch
  that drives day-1 uninstalls.

## 5. Use real pressure and leave a reason to continue

- A near-fail can be powerful when the board, score or trajectory truly supports it: last slot,
  last shot, one legal pair remaining. It can happen mid-round, not just on a card; don't fake it.
- Put the high point on an earned action, not at a fixed time or volume. Invite another challenge
  only from something the brief or game supports. An honest result with an open question works
  without an invented unlock or guaranteed win.
- **The end card continues the player's own state:**
  - their stats (kills, army, coins);
  - their build;
  - a progress bar that shows how little of the game they've seen ("Level 1 of 300");
  - the teased content beside the download CTA.

## 6. Carry this game's result into the ending

- Derive the visual from the actual outcome and the game's own UI or reference ending:
  a cleared link, the ball in the goal, or the resolved tray are different payoffs. A separate
  screen is fine if it fits. The legacy `PA.drawEndCard` look is optional, not the default.
- Keep one clear DOWNLOAD NOW action when a destination exists. No Replay or Play Again;
  don't delay the store exit to finish an animation.

## 7. Juice every action, never annoy

- An action gets the feedback it needs. Match the control and material, e.g. drag trajectory
  during aim, a metallic contact on a puck collision, or tile movement into the real tray slot.
- Make the payoff legible in the mix; duck the music if it masks a meaningful cue.
- **Never** loop a sound faster than about 3 times a second (rapid ticks become unbearable within
  seconds): thin it with `minGap`, or play one sound at the end of the action.
- Viewport audio can unlock on a blank touch. Keep the play clock and action cues tied to real
  moves, and do not include sound controls.
- CTA labels never include platform names. Localize download copy for English, Spanish, Portuguese,
  and every additional locale enabled by the brief.

## 8. Tune challenge to the actual mechanic

- A player who understands the action should be able to make meaningful progress. Preserve
  real failure risk or choose a mastery goal for open-ended play. Don't manufacture a win or force
  every loss to be one step short.

## 9. Make variants, not one ad

When variants are in scope, A/B different hooks or endings grounded in the same game. Choose
the variable to test based on what is uncertain in this brief.

## Checklist before shipping

- [ ] The feedback matches the first valid gesture and the player's progress is legible.
- [ ] Pressure, payoff and the reason to continue follow the real state or a justified adaptation.
- [ ] Any tease is grounded in the brief or reference, with no fabricated unlock.
- [ ] The ending shows the actual outcome with a clear download CTA when available.
- [ ] Audio is tested after a real interaction, including a blank tap for viewport audio. No audio
  glyphs, labels, controls or replay UI.
