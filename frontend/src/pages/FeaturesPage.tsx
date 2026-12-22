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
      <HeroSection />
      <FadeInSection>
        <HighlightsSection />
      </FadeInSection>
      <FadeInSection delay={40}>
        <ProvidersSection />
      </FadeInSection>
      <FadeInSection delay={40}>
        <UseCasesSection />
      </FadeInSection>
      <FadeInSection delay={40}>
        <FeaturesSection />
      </FadeInSection>
      <Footer />
    </>
  );
};

export default FeaturesPage;
