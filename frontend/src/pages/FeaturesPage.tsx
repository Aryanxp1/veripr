import React from 'react';
import HeroSection from '../components/HeroSection';
import HighlightsSection from '../components/HighlightsSection';
import ProvidersSection from '../components/ProvidersSection';
import UseCasesSection from '../components/UseCasesSection';
import FeaturesSection from '../components/FeaturesSection';
import Footer from '../components/Footer';
import FadeInSection from '../components/FadeInSection';

const FeaturesPage: React.FC = () => {
  return (
    <>
      <FadeInSection>
        <HeroSection />
      </FadeInSection>
      <FadeInSection delay={80}>
        <HighlightsSection />
      </FadeInSection>
      <FadeInSection delay={80}>
        <ProvidersSection />
      </FadeInSection>
      <FadeInSection delay={80}>
        <UseCasesSection />
      </FadeInSection>
      <FadeInSection delay={80}>
        <FeaturesSection />
      </FadeInSection>
      <FadeInSection>
        <Footer />
      </FadeInSection>
    </>
  );
};

export default FeaturesPage;
