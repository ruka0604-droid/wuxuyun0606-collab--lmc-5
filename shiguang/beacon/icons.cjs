// Run with Node + sharp to rebuild the toolbar icons.
const sharp=require('sharp');
(async()=>{
for (const on of [true,false]) {
 const svg=`<svg width="128" height="128" viewBox="0 0 128 128" xmlns="http://www.w3.org/2000/svg">
 <rect x="2" y="2" rx="32" width="124" height="124" fill="${on?'#133e57':'#415365'}"/>
 <g fill="${on?'#ffcb62':'#a6b9bf'}">
 <path d="M16 34L38 40V51L16 58ZM112 34L90 40V51L112 58Z"/>
 <rect x="48" y="34" width="32" height="20" rx="3"/>
 </g><path fill="#fff2cf" d="M41 29L64 11 87 29ZM38 58H90V65H83L89 101H39L45 65H38Z"/>
 <path fill="${on?'#cf6037':'#8194a1'}" d="M43 77L84 67 86 79 41 90Z"/>
 <path d="M17 106Q29 114 41 106T65 106T89 106T113 106" stroke="#8ad7cd" stroke-width="7" fill="none" stroke-linecap="round"/>
 </svg>`;
 for(const size of [16,32,48,128])await sharp(Buffer.from(svg)).resize(size,size).png().toFile('extension/'+(on?'on':'off')+size+'.png');
}
})();
