function o(n){let i=0,e=0;for(let t of n)i+=t,t>e&&(e=t);if(Number.isFinite(i))return{unit:1,sum:i};let r=0;for(let t of n)r+=t/e;return{unit:e,sum:r}}export{o as a};
