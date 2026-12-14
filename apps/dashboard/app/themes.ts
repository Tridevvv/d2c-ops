export const themes = {
  harbor: {
    name: "Copper Harbor",
    colors: ["#0b1823", "#70ebce", "#ffc380"],
    background: "#081520", ground: "#142b37", tile: "#23434a", street: "#173241",
    accent: "#59efd1", secondary: "#ffc380", light: "#a8e9ff",
  },
  cobalt: {
    name: "Cobalt District",
    colors: ["#10182c", "#87baff", "#c4a3ff"],
    background: "#0e1528", ground: "#1b2843", tile: "#293d5c", street: "#1c2c49",
    accent: "#79b7ff", secondary: "#c5a3ff", light: "#b4c5ff",
  },
  orchid: {
    name: "Orchid Night",
    colors: ["#211527", "#f5a5dc", "#a6eccd"],
    background: "#1b1023", ground: "#302039", tile: "#483452", street: "#32223f",
    accent: "#f5a5dc", secondary: "#a6eccd", light: "#f6c7ec",
  },
} as const;

export type ThemeName = keyof typeof themes;
export type Theme = (typeof themes)[ThemeName];
