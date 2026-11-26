export interface LotionPalette {
  background: string;
  text: string;
  secondary: string;
  marker: string;
  accent: string | null;
  codeBackground: string;
  inlineCode: string;
  rule: string;
  isDark: boolean;
}

export interface LotionTheme {
  id: string;
  name: string;
  light: LotionPalette | null;
  dark: LotionPalette | null;
}

export const LOTION_THEMES: readonly LotionTheme[] = [
  {
    "id": "paper",
    "name": "Paper",
    "light": {
      "background": "#FBFBFA",
      "text": "#1F1F1D",
      "secondary": "#6E6E6A",
      "marker": "#B3B3AD",
      "accent": null,
      "codeBackground": "#F3F3F1",
      "inlineCode": "#EEEEEB",
      "rule": "#E3E3E0",
      "isDark": false
    },
    "dark": {
      "background": "#1C1C1B",
      "text": "#E8E7E3",
      "secondary": "#9D9C97",
      "marker": "#5F5E5A",
      "accent": null,
      "codeBackground": "#252524",
      "inlineCode": "#2B2B2A",
      "rule": "#343432",
      "isDark": true
    }
  },
  {
    "id": "graphite",
    "name": "Graphite",
    "light": {
      "background": "#FFFFFF",
      "text": "#1D1D1F",
      "secondary": "#6E6E73",
      "marker": "#AEAEB2",
      "accent": null,
      "codeBackground": "#F5F5F7",
      "inlineCode": "#F0F0F2",
      "rule": "#E5E5EA",
      "isDark": false
    },
    "dark": {
      "background": "#161618",
      "text": "#F2F2F7",
      "secondary": "#98989D",
      "marker": "#55555A",
      "accent": null,
      "codeBackground": "#1F1F22",
      "inlineCode": "#26262A",
      "rule": "#2C2C30",
      "isDark": true
    }
  },
  {
    "id": "sepia",
    "name": "Sepia",
    "light": {
      "background": "#F7F1E6",
      "text": "#3B3027",
      "secondary": "#86735F",
      "marker": "#C4B39D",
      "accent": "#A8552A",
      "codeBackground": "#EFE6D5",
      "inlineCode": "#EBE1CE",
      "rule": "#E3D7C2",
      "isDark": false
    },
    "dark": {
      "background": "#1E1915",
      "text": "#EADFCC",
      "secondary": "#A8987F",
      "marker": "#665848",
      "accent": "#E09A63",
      "codeBackground": "#28211B",
      "inlineCode": "#2F2720",
      "rule": "#372E25",
      "isDark": true
    }
  },
  {
    "id": "nord",
    "name": "Nord",
    "light": {
      "background": "#F3F5F9",
      "text": "#2E3440",
      "secondary": "#5B6579",
      "marker": "#A7AFBE",
      "accent": "#5E81AC",
      "codeBackground": "#E9EDF3",
      "inlineCode": "#E4E9F0",
      "rule": "#DCE1EA",
      "isDark": false
    },
    "dark": {
      "background": "#2E3440",
      "text": "#D8DEE9",
      "secondary": "#9AA3B5",
      "marker": "#616E88",
      "accent": "#88C0D0",
      "codeBackground": "#353C4A",
      "inlineCode": "#3B4252",
      "rule": "#434C5E",
      "isDark": true
    }
  },
  {
    "id": "github-default",
    "name": "GitHub Default",
    "light": {
      "background": "#FFFFFF",
      "text": "#1F2328",
      "secondary": "#74777A",
      "marker": "#AEB0B2",
      "accent": "#0969DA",
      "codeBackground": "#F7F7F7",
      "inlineCode": "#F0F1F1",
      "rule": "#E6E7E7",
      "isDark": false
    },
    "dark": {
      "background": "#0D1117",
      "text": "#E6EDF3",
      "secondary": "#94999F",
      "marker": "#5B6066",
      "accent": "#2F81F7",
      "codeBackground": "#171B21",
      "inlineCode": "#1F242A",
      "rule": "#292E34",
      "isDark": true
    }
  },
  {
    "id": "github",
    "name": "GitHub Classic",
    "light": {
      "background": "#FFFFFF",
      "text": "#24292E",
      "secondary": "#777A7D",
      "marker": "#B0B2B4",
      "accent": "#0366D6",
      "codeBackground": "#F7F8F8",
      "inlineCode": "#F1F1F1",
      "rule": "#E7E7E8",
      "isDark": false
    },
    "dark": {
      "background": "#24292E",
      "text": "#E1E4E8",
      "secondary": "#999DA1",
      "marker": "#686C71",
      "accent": "#79B8FF",
      "codeBackground": "#2D3136",
      "inlineCode": "#34393E",
      "rule": "#3D4146",
      "isDark": true
    }
  },
  {
    "id": "github-high-contrast",
    "name": "GitHub High Contrast",
    "light": {
      "background": "#FFFFFF",
      "text": "#0E1116",
      "secondary": "#6A6B6F",
      "marker": "#A8A9AB",
      "accent": "#0349B4",
      "codeBackground": "#F7F7F7",
      "inlineCode": "#EFF0F0",
      "rule": "#E4E5E5",
      "isDark": false
    },
    "dark": {
      "background": "#0A0C10",
      "text": "#F0F3F6",
      "secondary": "#999B9F",
      "marker": "#5D5F63",
      "accent": "#71B7FF",
      "codeBackground": "#14161A",
      "inlineCode": "#1E2024",
      "rule": "#282A2E",
      "isDark": true
    }
  },
  {
    "id": "github-dimmed",
    "name": "GitHub Dimmed",
    "light": null,
    "dark": {
      "background": "#22272E",
      "text": "#ADBAC7",
      "secondary": "#78828D",
      "marker": "#545C65",
      "accent": "#539BF5",
      "codeBackground": "#282E35",
      "inlineCode": "#2E333B",
      "rule": "#343A42",
      "isDark": true
    }
  },
  {
    "id": "pierre",
    "name": "Pierre",
    "light": {
      "background": "#FFFFFF",
      "text": "#0A0A0A",
      "secondary": "#676767",
      "marker": "#A7A7A7",
      "accent": "#D32A61",
      "codeBackground": "#F6F6F6",
      "inlineCode": "#EFEFEF",
      "rule": "#E4E4E4",
      "isDark": false
    },
    "dark": {
      "background": "#0A0A0A",
      "text": "#FAFAFA",
      "secondary": "#9F9F9F",
      "marker": "#606060",
      "accent": "#009FFF",
      "codeBackground": "#151515",
      "inlineCode": "#1E1E1E",
      "rule": "#292929",
      "isDark": true
    }
  },
  {
    "id": "vscode",
    "name": "VS Code",
    "light": {
      "background": "#FFFFFF",
      "text": "#000000",
      "secondary": "#616161",
      "marker": "#A3A3A3",
      "accent": "#098658",
      "codeBackground": "#F6F6F6",
      "inlineCode": "#EEEEEE",
      "rule": "#E3E3E3",
      "isDark": false
    },
    "dark": {
      "background": "#1E1E1E",
      "text": "#D4D4D4",
      "secondary": "#8F8F8F",
      "marker": "#606060",
      "accent": "#B5CEA8",
      "codeBackground": "#262626",
      "inlineCode": "#2D2D2D",
      "rule": "#363636",
      "isDark": true
    }
  },
  {
    "id": "catppuccin",
    "name": "Catppuccin",
    "light": {
      "background": "#EFF1F5",
      "text": "#4C4F69",
      "secondary": "#8A8D9E",
      "marker": "#B4B7C3",
      "accent": "#1E66F5",
      "codeBackground": "#E9EBF0",
      "inlineCode": "#E4E6EC",
      "rule": "#DDDFE6",
      "isDark": false
    },
    "dark": {
      "background": "#1E1E2E",
      "text": "#CDD6F4",
      "secondary": "#8A90A9",
      "marker": "#5D6075",
      "accent": "#89B4FA",
      "codeBackground": "#262637",
      "inlineCode": "#2D2E3F",
      "rule": "#353648",
      "isDark": true
    }
  },
  {
    "id": "rose-pine",
    "name": "Rosé Pine",
    "light": {
      "background": "#FAF4ED",
      "text": "#575279",
      "secondary": "#9590A5",
      "marker": "#BFBAC3",
      "accent": "#907AA9",
      "codeBackground": "#F4EEE9",
      "inlineCode": "#EFE9E5",
      "rule": "#E8E2E0",
      "isDark": false
    },
    "dark": {
      "background": "#191724",
      "text": "#E0DEF4",
      "secondary": "#9492A5",
      "marker": "#615F6F",
      "accent": "#C4A7E7",
      "codeBackground": "#22202D",
      "inlineCode": "#2A2836",
      "rule": "#33313F",
      "isDark": true
    }
  },
  {
    "id": "solarized",
    "name": "Solarized",
    "light": {
      "background": "#FDF6E3",
      "text": "#657B83",
      "secondary": "#9FAAA7",
      "marker": "#C6CAC0",
      "accent": "#657B83",
      "codeBackground": "#F8F2E0",
      "inlineCode": "#F3EEDD",
      "rule": "#ECE8D8",
      "isDark": false
    },
    "dark": {
      "background": "#002B36",
      "text": "#839496",
      "secondary": "#516C72",
      "marker": "#2F5159",
      "accent": "#859900",
      "codeBackground": "#06303A",
      "inlineCode": "#0B343E",
      "rule": "#113942",
      "isDark": true
    }
  },
  {
    "id": "one",
    "name": "One",
    "light": {
      "background": "#FAFAFA",
      "text": "#383A42",
      "secondary": "#828388",
      "marker": "#B4B5B8",
      "accent": "#E45649",
      "codeBackground": "#F3F3F4",
      "inlineCode": "#EDEEEE",
      "rule": "#E5E5E6",
      "isDark": false
    },
    "dark": {
      "background": "#282C34",
      "text": "#ABB2BF",
      "secondary": "#797F8A",
      "marker": "#575C66",
      "accent": "#61AFEF",
      "codeBackground": "#2E323A",
      "inlineCode": "#333740",
      "rule": "#393D46",
      "isDark": true
    }
  },
  {
    "id": "vitesse",
    "name": "Vitesse",
    "light": {
      "background": "#FFFFFF",
      "text": "#393A34",
      "secondary": "#848581",
      "marker": "#B8B8B6",
      "accent": "#1C6B48",
      "codeBackground": "#F8F8F8",
      "inlineCode": "#F2F2F2",
      "rule": "#E9E9E9",
      "isDark": false
    },
    "dark": {
      "background": "#121212",
      "text": "#CECABE",
      "secondary": "#87847D",
      "marker": "#565450",
      "accent": "#4D9375",
      "codeBackground": "#1A1A1A",
      "inlineCode": "#222221",
      "rule": "#2A2A28",
      "isDark": true
    }
  },
  {
    "id": "everforest",
    "name": "Everforest",
    "light": {
      "background": "#FDF6E3",
      "text": "#5C6A72",
      "secondary": "#999F9D",
      "marker": "#C3C4BA",
      "accent": "#F85552",
      "codeBackground": "#F7F1DF",
      "inlineCode": "#F3EDDC",
      "rule": "#EBE7D7",
      "isDark": false
    },
    "dark": {
      "background": "#2D353B",
      "text": "#D3C6AA",
      "secondary": "#948F80",
      "marker": "#696963",
      "accent": "#A7C080",
      "codeBackground": "#343C40",
      "inlineCode": "#3B4144",
      "rule": "#434849",
      "isDark": true
    }
  },
  {
    "id": "gruvbox",
    "name": "Gruvbox",
    "light": {
      "background": "#FBF1C7",
      "text": "#3C3836",
      "secondary": "#857E6D",
      "marker": "#B6AE93",
      "accent": "#076678",
      "codeBackground": "#F4EBC2",
      "inlineCode": "#EFE5BE",
      "rule": "#E6DDB7",
      "isDark": false
    },
    "dark": {
      "background": "#282828",
      "text": "#EBDBB2",
      "secondary": "#A1977E",
      "marker": "#6E685A",
      "accent": "#83A598",
      "codeBackground": "#31302E",
      "inlineCode": "#393734",
      "rule": "#413F3A",
      "isDark": true
    }
  },
  {
    "id": "kanagawa",
    "name": "Kanagawa",
    "light": {
      "background": "#F2ECBC",
      "text": "#545464",
      "secondary": "#908E85",
      "marker": "#B9B59C",
      "accent": "#5E857A",
      "codeBackground": "#ECE7B9",
      "inlineCode": "#E8E2B6",
      "rule": "#E1DBB2",
      "isDark": false
    },
    "dark": {
      "background": "#1F1F28",
      "text": "#DCD7BA",
      "secondary": "#949183",
      "marker": "#63615D",
      "accent": "#6A9589",
      "codeBackground": "#28272F",
      "inlineCode": "#2F2F34",
      "rule": "#38373B",
      "isDark": true
    }
  },
  {
    "id": "night-owl",
    "name": "Night Owl",
    "light": {
      "background": "#FBFBFB",
      "text": "#403F53",
      "secondary": "#878693",
      "marker": "#B8B7BF",
      "accent": "#994CC3",
      "codeBackground": "#F4F4F5",
      "inlineCode": "#EFEFF0",
      "rule": "#E6E6E9",
      "isDark": false
    },
    "dark": {
      "background": "#011627",
      "text": "#D6DEEB",
      "secondary": "#8592A1",
      "marker": "#4E5E6E",
      "accent": "#FF869A",
      "codeBackground": "#0B1F30",
      "inlineCode": "#132738",
      "rule": "#1D3040",
      "isDark": true
    }
  },
  {
    "id": "material",
    "name": "Material",
    "light": {
      "background": "#FAFAFA",
      "text": "#90A4AE",
      "secondary": "#B8C5CB",
      "marker": "#D4DBDF",
      "accent": "#90A4AE",
      "codeBackground": "#F6F7F7",
      "inlineCode": "#F3F4F5",
      "rule": "#EEF1F2",
      "isDark": false
    },
    "dark": {
      "background": "#212121",
      "text": "#EEFFFF",
      "secondary": "#A0ABAB",
      "marker": "#6B7171",
      "accent": "#80CBC4",
      "codeBackground": "#2A2B2B",
      "inlineCode": "#323434",
      "rule": "#3C3E3E",
      "isDark": true
    }
  },
  {
    "id": "ayu",
    "name": "Ayu",
    "light": {
      "background": "#FCFCFC",
      "text": "#5C6166",
      "secondary": "#999C9F",
      "marker": "#C2C4C6",
      "accent": "#5C6166",
      "codeBackground": "#F6F7F7",
      "inlineCode": "#F2F2F2",
      "rule": "#EAEBEC",
      "isDark": false
    },
    "dark": {
      "background": "#10141C",
      "text": "#BFBDB6",
      "secondary": "#7C7D7B",
      "marker": "#4F5153",
      "accent": "#E6B450",
      "codeBackground": "#181C23",
      "inlineCode": "#1F2229",
      "rule": "#272A30",
      "isDark": true
    }
  },
  {
    "id": "min",
    "name": "Min",
    "light": {
      "background": "#FFFFFF",
      "text": "#212121",
      "secondary": "#757575",
      "marker": "#AFAFAF",
      "accent": "#000000",
      "codeBackground": "#F7F7F7",
      "inlineCode": "#F1F1F1",
      "rule": "#E7E7E7",
      "isDark": false
    },
    "dark": {
      "background": "#1F1F1F",
      "text": "#B392F0",
      "secondary": "#7B66A1",
      "marker": "#54486A",
      "accent": "#CCCCCC",
      "codeBackground": "#262428",
      "inlineCode": "#2C2931",
      "rule": "#322E3A",
      "isDark": true
    }
  },
  {
    "id": "dracula",
    "name": "Dracula",
    "light": null,
    "dark": {
      "background": "#282A36",
      "text": "#F8F8F2",
      "secondary": "#A9AAAB",
      "marker": "#73747A",
      "accent": "#8BE9FD",
      "codeBackground": "#31333E",
      "inlineCode": "#3A3C46",
      "rule": "#43454E",
      "isDark": true
    }
  },
  {
    "id": "tokyo-night",
    "name": "Tokyo Night",
    "light": null,
    "dark": {
      "background": "#1A1B26",
      "text": "#A9B1D6",
      "secondary": "#737893",
      "marker": "#4D5165",
      "accent": "#6183BB",
      "codeBackground": "#20222E",
      "inlineCode": "#262835",
      "rule": "#2D2E3D",
      "isDark": true
    }
  },
  {
    "id": "palenight",
    "name": "Palenight",
    "light": null,
    "dark": {
      "background": "#292D3E",
      "text": "#BABED8",
      "secondary": "#83879D",
      "marker": "#5D6175",
      "accent": "#80CBC4",
      "codeBackground": "#303445",
      "inlineCode": "#35394B",
      "rule": "#3C4052",
      "isDark": true
    }
  },
  {
    "id": "poimandres",
    "name": "Poimandres",
    "light": null,
    "dark": {
      "background": "#1B1E28",
      "text": "#A6ACCD",
      "secondary": "#71768E",
      "marker": "#4D5163",
      "accent": "#ADD7FF",
      "codeBackground": "#21242F",
      "inlineCode": "#272A36",
      "rule": "#2D303D",
      "isDark": true
    }
  },
  {
    "id": "monokai",
    "name": "Monokai",
    "light": null,
    "dark": {
      "background": "#272822",
      "text": "#F8F8F2",
      "secondary": "#A9A9A3",
      "marker": "#72736D",
      "accent": "#AE81FF",
      "codeBackground": "#30312B",
      "inlineCode": "#393A34",
      "rule": "#42433D",
      "isDark": true
    }
  },
  {
    "id": "vesper",
    "name": "Vesper",
    "light": null,
    "dark": {
      "background": "#101010",
      "text": "#FFFFFF",
      "secondary": "#A4A4A4",
      "marker": "#666666",
      "accent": "#FFC799",
      "codeBackground": "#1B1B1B",
      "inlineCode": "#242424",
      "rule": "#2F2F2F",
      "isDark": true
    }
  },
  {
    "id": "houston",
    "name": "Houston",
    "light": null,
    "dark": {
      "background": "#17191E",
      "text": "#EEF0F9",
      "secondary": "#9C9EA6",
      "marker": "#64666D",
      "accent": "#54B9FF",
      "codeBackground": "#212328",
      "inlineCode": "#292B31",
      "rule": "#33353A",
      "isDark": true
    }
  },
  {
    "id": "ayu-mirage",
    "name": "Ayu Mirage",
    "light": null,
    "dark": {
      "background": "#242936",
      "text": "#CCCAC2",
      "secondary": "#8C8D8D",
      "marker": "#606368",
      "accent": "#FFCC66",
      "codeBackground": "#2C303C",
      "inlineCode": "#323742",
      "rule": "#3A3E48",
      "isDark": true
    }
  },
  {
    "id": "horizon",
    "name": "Horizon",
    "light": {
      "background": "#FDF0ED",
      "text": "#333333",
      "secondary": "#807B7A",
      "marker": "#B4ACAA",
      "accent": "#E84A72",
      "codeBackground": "#F6E9E6",
      "inlineCode": "#F0E4E1",
      "rule": "#E7DBD9",
      "isDark": false
    },
    "dark": {
      "background": "#1C1E26",
      "text": "#D4D4D4",
      "secondary": "#8E8F92",
      "marker": "#5E6065",
      "accent": "#E95378",
      "codeBackground": "#24262E",
      "inlineCode": "#2C2D35",
      "rule": "#34363D",
      "isDark": true
    }
  },
  {
    "id": "slack",
    "name": "Slack",
    "light": {
      "background": "#FFFFFF",
      "text": "#000000",
      "secondary": "#616161",
      "marker": "#A3A3A3",
      "accent": "#110000",
      "codeBackground": "#F6F6F6",
      "inlineCode": "#EEEEEE",
      "rule": "#E3E3E3",
      "isDark": false
    },
    "dark": {
      "background": "#222222",
      "text": "#E6E6E6",
      "secondary": "#9C9C9C",
      "marker": "#696969",
      "accent": "#0077B5",
      "codeBackground": "#2B2B2B",
      "inlineCode": "#333333",
      "rule": "#3B3B3B",
      "isDark": true
    }
  },
  {
    "id": "catppuccin-frappe",
    "name": "Catppuccin Frappé",
    "light": null,
    "dark": {
      "background": "#303446",
      "text": "#C6D0F5",
      "secondary": "#8D95B2",
      "marker": "#666C85",
      "accent": "#8CAAEE",
      "codeBackground": "#373B4E",
      "inlineCode": "#3D4155",
      "rule": "#44485D",
      "isDark": true
    }
  },
  {
    "id": "catppuccin-macchiato",
    "name": "Catppuccin Macchiato",
    "light": null,
    "dark": {
      "background": "#24273A",
      "text": "#CAD3F5",
      "secondary": "#8B92AE",
      "marker": "#60657D",
      "accent": "#8AADF4",
      "codeBackground": "#2B2F42",
      "inlineCode": "#32364A",
      "rule": "#3A3D52",
      "isDark": true
    }
  },
  {
    "id": "rose-pine-moon",
    "name": "Rosé Pine Moon",
    "light": null,
    "dark": {
      "background": "#232136",
      "text": "#E0DEF4",
      "secondary": "#9896AC",
      "marker": "#67657A",
      "accent": "#C4A7E7",
      "codeBackground": "#2C2A3F",
      "inlineCode": "#333146",
      "rule": "#3C3A4F",
      "isDark": true
    }
  },
  {
    "id": "kanagawa-dragon",
    "name": "Kanagawa Dragon",
    "light": null,
    "dark": {
      "background": "#181616",
      "text": "#C5C9C5",
      "secondary": "#838582",
      "marker": "#565655",
      "accent": "#6A9589",
      "codeBackground": "#201E1E",
      "inlineCode": "#272525",
      "rule": "#2E2D2D",
      "isDark": true
    }
  },
  {
    "id": "material-ocean",
    "name": "Material Ocean",
    "light": null,
    "dark": {
      "background": "#0F111A",
      "text": "#BABED8",
      "secondary": "#797C90",
      "marker": "#4D4F5E",
      "accent": "#80CBC4",
      "codeBackground": "#171923",
      "inlineCode": "#1E202A",
      "rule": "#252733",
      "isDark": true
    }
  },
  {
    "id": "dracula-soft",
    "name": "Dracula Soft",
    "light": null,
    "dark": {
      "background": "#282A36",
      "text": "#F6F6F4",
      "secondary": "#A8A8AC",
      "marker": "#72737A",
      "accent": "#97E1F1",
      "codeBackground": "#31333F",
      "inlineCode": "#3A3B46",
      "rule": "#43454F",
      "isDark": true
    }
  },
  {
    "id": "vitesse-black",
    "name": "Vitesse Black",
    "light": null,
    "dark": {
      "background": "#000000",
      "text": "#AFACA2",
      "secondary": "#6C6B64",
      "marker": "#3F3E3A",
      "accent": "#4D9375",
      "codeBackground": "#080807",
      "inlineCode": "#0F0F0E",
      "rule": "#171615",
      "isDark": true
    }
  },
  {
    "id": "synthwave",
    "name": "Synthwave ’84",
    "light": null,
    "dark": {
      "background": "#262335",
      "text": "#D4D4D4",
      "secondary": "#929198",
      "marker": "#65636E",
      "accent": "#F97E72",
      "codeBackground": "#2E2B3C",
      "inlineCode": "#353243",
      "rule": "#3D3A4A",
      "isDark": true
    }
  },
  {
    "id": "laserwave",
    "name": "Laserwave",
    "light": null,
    "dark": {
      "background": "#27212E",
      "text": "#FFFFFF",
      "secondary": "#ADABB0",
      "marker": "#757179",
      "accent": "#B4DCE7",
      "codeBackground": "#312B37",
      "inlineCode": "#393440",
      "rule": "#433E49",
      "isDark": true
    }
  },
  {
    "id": "aurora-x",
    "name": "Aurora X",
    "light": null,
    "dark": {
      "background": "#07090F",
      "text": "#D4D4D4",
      "secondary": "#868789",
      "marker": "#515256",
      "accent": "#86A5FF",
      "codeBackground": "#101218",
      "inlineCode": "#181A20",
      "rule": "#222329",
      "isDark": true
    }
  },
  {
    "id": "andromeeda",
    "name": "Andromeeda",
    "light": null,
    "dark": {
      "background": "#23262E",
      "text": "#D5CED9",
      "secondary": "#918E98",
      "marker": "#63626C",
      "accent": "#C74DED",
      "codeBackground": "#2B2E36",
      "inlineCode": "#32343D",
      "rule": "#3A3C44",
      "isDark": true
    }
  },
  {
    "id": "plastic",
    "name": "Plastic",
    "light": null,
    "dark": {
      "background": "#21252B",
      "text": "#A9B2C3",
      "secondary": "#757C89",
      "marker": "#525862",
      "accent": "#E06C75",
      "codeBackground": "#272B32",
      "inlineCode": "#2D3138",
      "rule": "#33373F",
      "isDark": true
    }
  },
  {
    "id": "red",
    "name": "Red",
    "light": null,
    "dark": {
      "background": "#390000",
      "text": "#F8F8F8",
      "secondary": "#AF9A9A",
      "marker": "#7E5959",
      "accent": "#F12727",
      "codeBackground": "#420B0B",
      "inlineCode": "#491515",
      "rule": "#522020",
      "isDark": true
    }
  },
  {
    "id": "snazzy",
    "name": "Snazzy Light",
    "light": {
      "background": "#FAFBFC",
      "text": "#565869",
      "secondary": "#9496A1",
      "marker": "#BFC0C7",
      "accent": "#565869",
      "codeBackground": "#F4F5F7",
      "inlineCode": "#EFF0F2",
      "rule": "#E8E9EC",
      "isDark": false
    },
    "dark": null
  }
] as const;
