export const themes = {
  harbor: {
    name: "Midnight Metro",
    colors: ["#080e1b", "#64f7d6", "#f6b876"],
    background: "#060d1b", ground: "#142639", tile: "#233849", street: "#101d2e",
    accent: "#64f7d6", secondary: "#f6b876", light: "#a6c5ff",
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
