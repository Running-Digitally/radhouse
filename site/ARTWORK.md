# Lake illustrations

The built-in ImageGen tool created the [day illustration](public/images/lake-day.webp)
and edited it for the [night illustration](public/images/lake-night.webp). Both
retain the full composition. They were encoded with `cwebp -m 6` at quality 91
and 90 respectively. The moving birds, smoke and glints are separate SVG
elements on the page. The public site uses system fonts and the original
Radhouse brand assets.

For small displays, encode both lake images with `cwebp -m 6 -resize 1256 0 -q 82`.
The compact theme links use 144-pixel WebP thumbnails at quality 83 and a
256-pixel WebP copy of Echo at quality 91. The gallery retains the full
portraits and original videos.

## Day prompt

```text
A very wide panoramic 2.15:1 landscape illustration for an open source personal assistant named Radhouse. Artwork only, absolutely no text, marks, symbols, border or UI elements. A striking mid-century screenprinted Canadian national parks travel poster, beautifully art-directed with visible subtle ink grain and overlapping planes of gouache, bold simplified shapes, hand drawn, crisp graphic edges, not photographic or 3D. Dramatic, serene, evocative, premium. Composition is vital: left 48 percent must be extremely light nearly empty warm ivory sky and pale mist right down to the bottom fifth for later dark typography. Keep the top 15 percent empty warm ivory sky across the full width as well. All focal interest on the right. On the RIGHT at 74 percent across and 60 percent down, a beautiful substantial architect-designed nordic lakeside cabin on a rocky forested bank, three-quarter view across the water. Its dark pine green wood facade has a round amber attic window like a hearth, a tall pitched burnt sienna roof with a little chimney, a broad wall of warmly glowing honey glass panes with visible mullions reflecting in the lake and a welcoming deck with wooden steps to a little dock. One small red-orange canoe moored next to the dock. Tall elegant evergreen pine tree silhouettes behind it on the right flank, detailed grasses and ochre red shrubs, dusty layered jade and pale sage mountains dissolve off into the light cream mist towards the LEFT. A large flat persimmon sun above the mountains around x=61%, y=34%. Airy pale clouds. The bottom 22% is calm teal lake with exquisitely drawn broken horizontal reflections of the cabin, sun and dark pines. A few foreground silhouettes of grassy reeds at the lower edges. Restrained palette of deep pine, desaturated jade, cool mint, ochre and vibrant burnt orange, warm cream paper. Keep the house distinct and prominent, keep left side clean with ample negative space and no objects in the sky. No birds or people. Full bleed.
```

## Night edit prompt

The daytime illustration was the sole reference.

```text
Use case: lighting-weather. Edit this exact illustration into its nighttime counterpart for an interactive day/night switch. Change ONLY the lighting and colors to night. Preserve 2.1:1 edge to edge aspect, composition, features, size, position and cropping exactly, so I can crossfade the two illustrations without shifting anything. Keep identical architecture, canoe, all pine trees and dock. Keep the precise midcentury Canadian park screenprint style and ink grain. The sky should be dark ink petrol blue, with only a sparse scattering of tiny soft ivory stars, a very soft desaturated turquoise deep forest twilight on the distant mountains. Replace the sun with a pale creamy yellow full moon of EXACTLY the same size and position. The house emits a warm soft amber light from all its windows reflecting in the deep blue lake. The left half must be a very dark deep petrol navy sky kept mostly empty for white type to be added later. No text or letters, no border.
```
