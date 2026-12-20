function t(e,o){let n=e.lastIndexOf("{",o-1),r=e.lastIndexOf(`
`,n)+1;for(;e[r]===" "||e[r]==="	";)r++;return{start:r,end:n+1}}function s(e,o,n){return{severity:"error",code:"EMBED_DEPTH",message:`The \`mermaid ${o}\` block is nested more than 4 deep.`,range:t(e,n)}}export{t as a,s as b};
